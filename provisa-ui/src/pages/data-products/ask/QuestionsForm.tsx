// Copyright (c) 2026 Kenneth Stott
// Canary: 4dc8331b-484b-40ea-bcdf-ea748aadb19b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2180 (THE ASK ROW IS THE OWNER'S LIST): the owner's form for a data product's questions, the
// whole list at once. Each has its words and, optionally, a saved query: written here, or taken from
// the SQL queries the owner keeps in Favorites (a copy: changing the favorite changes no product).

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Group, Textarea, TextInput } from "@mantine/core";
import { Trash2 } from "lucide-react";
import { saveQuestions, type ProductQuestion } from "../../../api/dataProductQuestions";
import { CreateButton } from "../../../components/CreateButton";
import { Select } from "../../../components/Select";
import { Tip } from "../../../components/Tip";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../../components/form/FormLayout";
import { usePanelDirty } from "../../../components/list/panelLeave";
import { useFavorites } from "../../../hooks/useFavorites";

interface Draft {
  key: number;
  question: string;
  query: string;
}

const written = (drafts: Draft[]): ProductQuestion[] =>
  drafts.map((d) => ({ question: d.question.trim(), query: d.query.trim() || null }));

export function QuestionsForm({
  productId,
  questions,
  onSaved,
  onCancel,
}: {
  productId: string;
  questions: ProductQuestion[];
  onSaved: (saved: ProductQuestion[]) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [drafts, setDrafts] = useState<Draft[]>(() =>
    (questions.length > 0 ? questions : [{ question: "", query: null }]).map((q, key) => ({
      key,
      question: q.question,
      query: q.query ?? "",
    })),
  );
  const [nextKey, setNextKey] = useState(drafts.length);
  const [submitted, setSubmitted] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const { favorites, error: favoritesError } = useFavorites();
  const saved = (favorites ?? []).filter((f) => f.kind === "query" && f.language === "sql");
  usePanelDirty(
    JSON.stringify(written(drafts).filter((d) => d.question !== "" || d.query !== null)) !==
      JSON.stringify(questions),
    t("dataProductOffers.askEdit"),
  );

  const set = (key: number, patch: Partial<Draft>) =>
    setDrafts((held) => held.map((d) => (d.key === key ? { ...d, ...patch } : d)));

  const save = async () => {
    setSubmitted(true);
    const list = written(drafts);
    if (list.some((q) => q.question === "")) return;
    try {
      onSaved(await saveQuestions(productId, list));
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <FormLayout data-testid="data-product-questions-form">
      {favoritesError !== "" && (
        <FormField size="full">
          <Alert color="red" data-testid="data-product-questions-favorites-error">
            {favoritesError}
          </Alert>
        </FormField>
      )}
      {drafts.map((d, i) => (
        <FieldGroup row key={d.key} data-testid={`data-product-question-edit-${i}`}>
          <FormField size="full">
            <Group align="flex-end" gap="xs" wrap="nowrap">
              <TextInput
                style={{ flex: 1 }}
                label={t("dataProductOffers.askQuestion")}
                required
                value={d.question}
                error={
                  submitted && d.question.trim() === ""
                    ? t("dataProductsTab.fieldRequired")
                    : undefined
                }
                onChange={(e) => set(d.key, { question: e.currentTarget.value })}
                data-testid={`data-product-question-text-${i}`}
              />
              <Tip text={t("dataProductOffers.askRemove", { number: i + 1 })} named>
                <ActionIcon
                  variant="subtle"
                  color="red"
                  size="input-sm"
                  aria-label={t("dataProductOffers.askRemove", { number: i + 1 })}
                  onClick={() => setDrafts((held) => held.filter((x) => x.key !== d.key))}
                  data-testid={`data-product-question-remove-${i}`}
                >
                  <Trash2 size={14} />
                </ActionIcon>
              </Tip>
            </Group>
          </FormField>
          {saved.length > 0 && (
            <FormField size="medium">
              <Select
                label={t("dataProductOffers.askFromFavorites")}
                searchable
                data={saved.map((f) => ({ value: String(f.id), label: f.label }))}
                value={null}
                onChange={(id) => {
                  const picked = saved.find((f) => String(f.id) === id);
                  if (picked?.text) set(d.key, { query: picked.text });
                }}
                data-testid={`data-product-question-favorite-${i}`}
              />
            </FormField>
          )}
          <FormField size="full" hint={t("dataProductOffers.askQueryHint")}>
            <Textarea
              label={t("dataProductOffers.askQuery")}
              autosize
              minRows={2}
              maxRows={12}
              styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)" } }}
              value={d.query}
              onChange={(e) => set(d.key, { query: e.currentTarget.value })}
              data-testid={`data-product-question-query-${i}`}
            />
          </FormField>
        </FieldGroup>
      ))}
      <FormField size="full">
        <CreateButton
          size="xs"
          variant="light"
          label={t("dataProductOffers.askQuestion")}
          onClick={() => {
            setDrafts((held) => [...held, { key: nextKey, question: "", query: "" }]);
            setNextKey((n) => n + 1);
          }}
          data-testid="data-product-question-add"
        />
      </FormField>
      <FormFooter
        onSave={save}
        onCancel={onCancel}
        saveProps={{ "data-testid": "data-product-questions-save" }}
        problem={problem}
        data-testid="data-product-questions-footer"
      />
    </FormLayout>
  );
}
