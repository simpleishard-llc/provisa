// Copyright (c) 2026 Kenneth Stott
// Canary: 44c33ec5-9952-4b2f-887f-368b522cc202
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2180 (THE ASK ROW IS THE OWNER'S LIST): a data product's Ask section -- the questions its
// owner wrote on it. One with a saved query is run here as the reader's role, by the path any SQL
// of theirs takes; where that role may not run it, the section says so and shows no rows. One
// without opens the chat with the question written and not sent. Whoever may edit the product
// edits the list.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Alert, Button, Code, Group, Loader, Stack, Text } from "@mantine/core";
import { runSql } from "../../../api/admin";
import { fetchQuestions, type ProductQuestion } from "../../../api/dataProductQuestions";
import { ResultRedirectNotice } from "../../../components/ResultRedirectNotice";
import { EmptyState } from "../../../components/list/EmptyState";
import { useCapability } from "../../../hooks/useCapability";
import { ResultsGrid } from "../../sql/ResultsGrid";
import { useResultsGrid } from "../../sql/useResultsGrid";
import { QuestionsForm } from "./QuestionsForm";

type Answer = Awaited<ReturnType<typeof runSql>>;

function AnswerRows({ answer, query }: { answer: Answer; query: string }) {
  const { t } = useTranslation();
  const grid = useResultsGrid(answer.rows, answer.columns, `ask:${query}`);
  if (answer.redirect) return <ResultRedirectNotice redirect={answer.redirect} />;
  return (
    <Stack gap={4} data-testid="data-product-question-rows">
      {answer.warnings?.map((w) => (
        <Text key={w.code} size="xs" c="dimmed">
          {w.message}
        </Text>
      ))}
      {answer.rows.length === 0 && (
        <Text size="sm" c="dimmed">
          {t("dataProductOffers.askNoRows")}
        </Text>
      )}
      <ResultsGrid grid={grid} totalRowCount={answer.rows.length} />
    </Stack>
  );
}

function Question({
  entry,
  actingRole,
  testId,
}: {
  entry: ProductQuestion;
  actingRole: string | null;
  testId: string;
}) {
  const { t } = useTranslation();
  const mayChat = useCapability("chat");
  const [running, setRunning] = useState(false);
  // The answer is the role's it was run as: another role acting is shown none of it.
  const [ran, setRan] = useState<{ role: string; answer: Answer } | null>(null);
  const answer = ran !== null && ran.role === actingRole ? ran.answer : null;
  const { question, query } = entry;

  const run = async (sql: string, role: string) => {
    setRunning(true);
    try {
      setRan({ role, answer: await runSql(sql, role) });
    } finally {
      setRunning(false);
    }
  };

  return (
    <Stack gap={4} data-testid={testId}>
      <Group justify="space-between" wrap="nowrap" align="flex-start">
        <Text size="sm" fw={500} style={{ minWidth: 0 }}>
          {question}
        </Text>
        {query !== null && actingRole !== null && (
          <Button
            size="compact-xs"
            variant="light"
            loading={running}
            onClick={() => void run(query, actingRole)}
            data-changes="true"
            data-testid={`${testId}-run`}
            style={{ flexShrink: 0 }}
          >
            {t("dataProductOffers.askRun")}
          </Button>
        )}
        {query === null && mayChat && (
          <Button
            size="compact-xs"
            variant="light"
            component={Link}
            to="/explore"
            state={{ mcpDraft: question }}
            data-testid={`${testId}-chat`}
            style={{ flexShrink: 0 }}
          >
            {t("dataProductOffers.askInChat")}
          </Button>
        )}
      </Group>
      {query !== null && (
        <Code block data-testid={`${testId}-query`}>
          {query}
        </Code>
      )}
      {answer?.refused && (
        <Alert color="yellow" data-testid={`${testId}-refused`}>
          <Text size="sm">{t("dataProductOffers.askRefused")}</Text>
          <Text size="xs" c="dimmed">
            {answer.error}
          </Text>
        </Alert>
      )}
      {answer?.error && !answer.refused && (
        <Alert color="red" data-testid={`${testId}-error`}>
          {answer.error}
        </Alert>
      )}
      {answer && !answer.error && query !== null && <AnswerRows answer={answer} query={query} />}
    </Stack>
  );
}

export function AskSection({
  productId,
  canEdit,
  actingRole,
  onLoaded,
}: {
  productId: string;
  canEdit: boolean;
  /** The role (or roles) the reader acts as: a question's query runs as it. */
  actingRole: string | null;
  /** Its questions, each time they are read or saved: the section's summary is their count. */
  onLoaded: (questions: ProductQuestion[]) => void;
}) {
  const { t } = useTranslation();
  const [questions, setQuestions] = useState<ProductQuestion[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  useEffect(() => {
    let live = true;
    fetchQuestions(productId).then(
      (read) => {
        if (!live) return;
        setQuestions(read);
        onLoaded(read);
      },
      (e: unknown) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read again for another product, not on a new callback.
  }, [productId]);

  if (error !== null) {
    return (
      <Alert color="red" data-testid="data-product-questions-error">
        {error}
      </Alert>
    );
  }
  if (questions === null) return <Loader size="sm" data-testid="data-product-questions-loading" />;
  if (editing) {
    return (
      <QuestionsForm
        productId={productId}
        questions={questions}
        onCancel={() => setEditing(false)}
        onSaved={(saved) => {
          setQuestions(saved);
          onLoaded(saved);
          setEditing(false);
        }}
      />
    );
  }
  return (
    <Stack gap="md" data-testid={`data-product-questions-${productId}`}>
      {questions.length === 0 && (
        <EmptyState
          testId="data-product-questions-empty"
          message={t("dataProductOffers.askNone")}
          {...(canEdit
            ? {
                action: {
                  label: t("dataProductOffers.askWrite"),
                  onClick: () => setEditing(true),
                },
              }
            : { readOnlyReason: t("dataProductOffers.askReadOnly") })}
        />
      )}
      {questions.map((entry, i) => (
        <Question
          key={`${i}:${entry.question}:${entry.query}`}
          entry={entry}
          actingRole={actingRole}
          testId={`data-product-question-${i}`}
        />
      ))}
      {canEdit && questions.length > 0 && (
        <div>
          <Button
            size="xs"
            variant="light"
            onClick={() => setEditing(true)}
            data-testid="data-product-questions-edit"
          >
            {t("dataProductOffers.askEdit")}
          </Button>
        </div>
      )}
    </Stack>
  );
}
