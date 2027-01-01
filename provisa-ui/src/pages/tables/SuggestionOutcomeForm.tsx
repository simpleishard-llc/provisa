// Copyright (c) 2026 Kenneth Stott
// Canary: 39eb6f47-5b83-42c9-96ee-d8312d1519e7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: what came of a suggestion, recorded by whoever received it: a product built from it,
// its tables added to a product there is, or declined with a reason. Its suggester is told.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Textarea } from "@mantine/core";
import {
  recordOutcome,
  SUGGESTION_OUTCOMES,
  type Suggestion,
  type SuggestionOutcome,
} from "../../api/productSuggestions";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { Select } from "../../components/Select";
import { useDataProducts } from "../../hooks/useAdminQueries";
import { errorText } from "./suggestionCounts";

export function SuggestionOutcomeForm({
  suggestion,
  onDone,
  onCancel,
}: {
  suggestion: Suggestion;
  onDone: (decided: Suggestion) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const { dataProducts } = useDataProducts();
  const [outcome, setOutcome] = useState<SuggestionOutcome | null>(null);
  const [product, setProduct] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const declined = outcome === "declined";
  const required = useRequiredFields<"outcome" | "product" | "reason">({
    outcome,
    ...(declined ? { reason } : {}),
    ...(outcome !== null && !declined ? { product } : {}),
  });
  const submit = () => {
    if (!required.validate() || outcome === null) return;
    setSaving(true);
    setError(null);
    recordOutcome(suggestion.id, {
      outcome,
      ...(declined ? { reason: reason.trim() } : { product_id: product }),
    })
      .then(onDone, (e: unknown) => setError(errorText(e)))
      .finally(() => setSaving(false));
  };
  return (
    <FormLayout data-testid={`suggestion-${suggestion.id}-outcome-form`}>
      <FormField size="medium">
        <Select
          label={t("suggestProduct.outcome")}
          {...required.field("outcome")}
          data={SUGGESTION_OUTCOMES.map((o) => ({
            value: o,
            label: t(`suggestProduct.outcome_${o}`),
          }))}
          value={outcome}
          onChange={(v) => setOutcome(v as SuggestionOutcome | null)}
          data-testid={`suggestion-${suggestion.id}-outcome`}
        />
      </FormField>
      {outcome !== null && !declined && (
        <FormField size="medium" hint={t("suggestProduct.productHint")}>
          <Select
            label={t("suggestProduct.product")}
            {...required.field("product")}
            searchable
            data={dataProducts
              .filter((p) => p.domainId === suggestion.domain_id)
              .map((p) => ({ value: p.id, label: p.name }))}
            value={product}
            onChange={setProduct}
            data-testid={`suggestion-${suggestion.id}-product`}
          />
        </FormField>
      )}
      {declined && (
        <FormField size="full">
          <Textarea
            label={t("suggestProduct.declineReason")}
            {...required.field("reason")}
            autosize
            minRows={2}
            value={reason}
            onChange={(e) => setReason(e.currentTarget.value)}
            data-testid={`suggestion-${suggestion.id}-decline-reason`}
          />
        </FormField>
      )}
      <FormFooter
        onCancel={onCancel}
        problem={error}
        action={
          <Button
            data-changes="true"
            onClick={submit}
            loading={saving}
            data-testid={`suggestion-${suggestion.id}-record`}
          >
            {t("suggestProduct.record")}
          </Button>
        }
      />
    </FormLayout>
  );
}
