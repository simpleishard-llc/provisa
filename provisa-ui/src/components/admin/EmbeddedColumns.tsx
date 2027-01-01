// Copyright (c) 2026 Kenneth Stott
// Canary: fb1d2cd3-34a5-4e07-9fc8-bda9699b0eb7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: the embedding of each natural_language column, on the Scheduled Tasks page: how far it
// has got, how fast, how its last run ended, the model and its service, and, for a caller who
// manages the column, run now, pause and resume.

import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Badge, Group, Stack, Table, Text, Title } from "@mantine/core";
import { Pause, Play, RefreshCw } from "lucide-react";
import { entityName } from "../entityName";
import {
  useManageTextEmbedding,
  useTextEmbeddings,
  type TextEmbedding,
  type TextEmbeddingState,
} from "../../hooks/useTextEmbeddings";
import { serverMessage } from "../../i18n/serverMessage";
import { matchesQuery } from "../../lib/searchItems";
import type { MutationResult } from "../../types/admin";
import { useEmbeddingWords } from "../embedding/useEmbeddingWords";
import { EntityLink } from "../EntityLink";
import {
  ListActions,
  ListActionsHead,
  ListEmpty,
  ListHead,
  ListItems,
  ListPager,
  ListRow,
  ListTable,
} from "../list/ListTable";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { Tip } from "../Tip";

const STATE_COLOR: Record<TextEmbeddingState, string> = {
  no_key: "yellow",
  waiting: "gray",
  requested: "blue",
  running: "blue",
  paused: "gray",
  failed: "red",
  finished: "green",
};

const keyOf = (e: TextEmbedding) => `${e.tableId}.${e.columnName}`;
const nameOf = (e: TextEmbedding) => `${e.tableName}.${e.columnName}`;

/** A line under a cell's value. It wraps as narrow as its column is drawn, so the six columns stay
 * inside a 1280 wide window. */
function Detail({
  text,
  color = "dimmed",
  testId,
}: {
  text: ReactNode;
  color?: string;
  testId?: string;
}) {
  if (text === null) return null;
  return (
    <Text fz="xs" c={color} data-testid={testId} style={{ overflowWrap: "anywhere" }}>
      {text}
    </Text>
  );
}

/** `search` is the page's filter: a column is listed while its row shows the text. */
export function EmbeddedColumns({ search }: { search: string }) {
  const { t } = useTranslation();
  const { embeddings, error } = useTextEmbeddings(null);
  const { runNow, setPaused } = useManageTextEmbedding();
  const words = useEmbeddingWords();
  const [busy, setBusy] = useState<string | null>(null);
  const [refusal, setRefusal] = useState("");

  const act = async (e: TextEmbedding, ask: () => Promise<MutationResult>) => {
    setBusy(keyOf(e));
    setRefusal("");
    try {
      const result = await ask();
      if (!result.success) setRefusal(serverMessage(result, result.message));
    } catch (err) {
      setRefusal(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const columns: ListColumn<TextEmbedding>[] = [
    { key: "column", label: t("textEmbedding.colColumn"), sortValue: nameOf },
    {
      key: "state",
      label: t("textEmbedding.colState"),
      sortValue: words.state,
      groupValue: words.state,
    },
    {
      key: "embedded",
      label: t("textEmbedding.colEmbedded"),
      sortValue: (e) => e.embedded ?? 0,
    },
    {
      key: "lastRun",
      label: t("textEmbedding.colLastRun"),
      sortValue: (e) => e.finishedAt ?? "",
    },
    {
      key: "model",
      label: t("textEmbedding.colModel"),
      sortValue: (e) => e.model ?? "",
      groupValue: (e) => e.model ?? "",
    },
  ];
  const shown = (embeddings ?? []).filter((e) =>
    matchesQuery(
      [
        nameOf(e),
        e.domainId,
        words.state(e),
        words.problem(e),
        words.counted(e) ?? t("textEmbedding.none"),
        words.pace(e),
        words.refused(e),
        words.finishedAt(e) ?? t("textEmbedding.never"),
        words.changes(e),
        e.model,
        words.service(e),
      ],
      search,
    ),
  );
  const sortGroup = useListSortGroup(shown, columns, "text-embeddings");
  return (
    <section data-testid="text-embeddings">
      <Title order={3}>{t("textEmbedding.title")}</Title>
      <Text size="sm" c="dimmed" mb="sm">
        {t("textEmbedding.help")}
      </Text>
      <Stack gap="md">
        {error && (
          <Alert color="red" data-testid="text-embeddings-error">
            {t("textEmbedding.loadFailed", { error: error.message })}
          </Alert>
        )}
        {refusal && (
          <Alert color="red" data-testid="text-embeddings-refusal">
            {refusal}
          </Alert>
        )}
        {embeddings !== null && (
          <>
            <ListTable minWidth={860} testId="text-embeddings-list">
              <ListHead
                sortGroup={sortGroup}
                columns={[
                  { col: "column" },
                  { col: "state" },
                  { col: "embedded" },
                  { col: "lastRun" },
                  { col: "model" },
                  <ListActionsHead key="actions">{t("textEmbedding.colActions")}</ListActionsHead>,
                ]}
              />
              <Table.Tbody>
                {shown.length === 0 && (
                  <ListEmpty colSpan={6} testId="text-embeddings-empty">
                    {embeddings.length === 0
                      ? t("textEmbedding.empty")
                      : t("textEmbedding.noMatch")}
                  </ListEmpty>
                )}
                <ListItems
                  state={sortGroup}
                  colSpan={6}
                  rowKey={keyOf}
                  render={(e) => {
                    const name = nameOf(e);
                    const problem = words.problem(e);
                    const runs = e.state !== "no_key";
                    return (
                      <ListRow key={keyOf(e)} testId={`text-embedding-row-${name}`}>
                        <Table.Td>
                          <Stack gap={2}>
                            <span>
                              <EntityLink kind="table" id={e.tableId}>
                                {e.tableName}
                              </EntityLink>
                              .{e.columnName}
                            </span>
                            <Detail text={entityName("domain", e.domainId)} />
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2} align="flex-start">
                            <Badge variant="light" color={STATE_COLOR[e.state]}>
                              {words.state(e)}
                            </Badge>
                            <Detail
                              text={problem}
                              color="red"
                              testId={`text-embedding-problem-${name}`}
                            />
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2}>
                            <Text fz="sm">{words.counted(e) ?? t("textEmbedding.none")}</Text>
                            <Detail text={words.pace(e)} />
                            <Detail text={words.refused(e)} />
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2}>
                            <Text fz="sm">{words.finishedAt(e) ?? t("textEmbedding.never")}</Text>
                            <Detail text={words.changes(e)} />
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2}>
                            <Text fz="sm">{e.model ?? t("textEmbedding.none")}</Text>
                            <Detail text={words.service(e)} />
                          </Stack>
                        </Table.Td>
                        <ListActions>
                          {e.canManage && runs && (
                            <Group gap="xs" wrap="nowrap">
                              {e.state !== "paused" && (
                                <Tip text={t("textEmbedding.runNow", { name })} named>
                                  <ActionIcon
                                    variant="subtle"
                                    aria-label={t("textEmbedding.runNow", { name })}
                                    disabled={
                                      busy === keyOf(e) ||
                                      e.state === "running" ||
                                      e.state === "requested"
                                    }
                                    onClick={() => act(e, () => runNow(e))}
                                    data-changes="true"
                                    data-testid={`text-embedding-run-${name}`}
                                  >
                                    <RefreshCw size={14} />
                                  </ActionIcon>
                                </Tip>
                              )}
                              <Tip
                                text={t(
                                  e.state === "paused"
                                    ? "textEmbedding.resume"
                                    : "textEmbedding.pause",
                                  { name },
                                )}
                                named
                              >
                                <ActionIcon
                                  variant="subtle"
                                  aria-label={t(
                                    e.state === "paused"
                                      ? "textEmbedding.resume"
                                      : "textEmbedding.pause",
                                    { name },
                                  )}
                                  disabled={busy === keyOf(e)}
                                  onClick={() => act(e, () => setPaused(e, e.state !== "paused"))}
                                  data-changes="true"
                                  data-testid={`text-embedding-pause-${name}`}
                                >
                                  {e.state === "paused" ? <Play size={14} /> : <Pause size={14} />}
                                </ActionIcon>
                              </Tip>
                            </Group>
                          )}
                        </ListActions>
                      </ListRow>
                    );
                  }}
                />
              </Table.Tbody>
            </ListTable>
            <ListPager state={sortGroup} />
          </>
        )}
      </Stack>
    </section>
  );
}
