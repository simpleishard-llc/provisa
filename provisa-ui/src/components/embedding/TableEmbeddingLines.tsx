// Copyright (c) 2026 Kenneth Stott
// Canary: 2f298504-07d0-4cd3-925d-da619f1d912b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: where the embedding of a table's natural_language columns stands, on the table's own
// page: for each, the words the Scheduled Tasks page says of it. Nothing for a table with none.

import { useTranslation } from "react-i18next";
import { Alert, Stack, Text } from "@mantine/core";
import { useTextEmbeddings } from "../../hooks/useTextEmbeddings";
import { useEmbeddingWords } from "./useEmbeddingWords";

export function TableEmbeddingLines({ tableId }: { tableId: number }) {
  const { t } = useTranslation();
  const { embeddings, error } = useTextEmbeddings(tableId);
  const words = useEmbeddingWords();
  if (error)
    return (
      <Alert color="red" mt="xs" data-testid="table-embedding-error">
        {t("textEmbedding.loadFailed", { error: error.message })}
      </Alert>
    );
  if (embeddings === null || embeddings.length === 0) return null;
  return (
    <Stack gap={2} mt="xs" data-testid="table-embedding">
      {embeddings.map((e) => {
        const finishedAt = words.finishedAt(e);
        const parts = [
          words.state(e),
          words.counted(e),
          words.pace(e),
          words.refused(e),
          finishedAt && t("textEmbedding.lastFinished", { when: finishedAt }),
          words.changes(e),
          e.model,
          words.service(e),
        ].filter((part): part is string => Boolean(part));
        const problem = words.problem(e);
        return (
          <div key={e.columnName}>
            <Text size="xs" c="dimmed" data-testid={`table-embedding-${e.columnName}`}>
              {t("textEmbedding.ofColumn", { column: e.columnName })} {parts.join(" · ")}
            </Text>
            {problem && (
              <Text size="xs" c="red" data-testid={`table-embedding-problem-${e.columnName}`}>
                {problem}
              </Text>
            )}
          </div>
        );
      })}
    </Stack>
  );
}
