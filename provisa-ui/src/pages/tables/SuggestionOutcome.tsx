// Copyright (c) 2026 Kenneth Stott
// Canary: 02b78bce-720a-4b67-89fa-6fb652b7b465
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: what came of a suggestion, as its suggester and its recipients read it.

import { useTranslation } from "react-i18next";
import { Badge, Stack, Text } from "@mantine/core";
import type { Suggestion } from "../../api/productSuggestions";

export function SuggestionOutcomeView({ suggestion }: { suggestion: Suggestion }) {
  const { t } = useTranslation();
  const { outcome } = suggestion;
  const what = outcome === "declined" ? suggestion.decline_reason : suggestion.product_id;
  return (
    <Stack gap={2} align="flex-start" data-testid={`suggestion-${suggestion.id}-outcome-shown`}>
      <Badge
        size="sm"
        variant="light"
        miw="max-content"
        color={outcome === null ? "yellow" : outcome === "declined" ? "red" : "green"}
      >
        {t(`suggestProduct.outcome_${outcome ?? "waiting"}`)}
      </Badge>
      {what !== null && <Text size="xs">{what}</Text>}
    </Stack>
  );
}
