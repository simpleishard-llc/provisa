// Copyright (c) 2026 Kenneth Stott
// Canary: 926fd7cd-ce58-4bf2-8ac1-571581909ac7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Split out of GlossaryTab.tsx to keep that file under the max-lines limit. The Ontology page's AI
// drafts over every term the viewer's domains hold (the header's sparkle menu): relationships
// between the terms, and the definitions the terms lack. Each reports its count when done; the
// page reads the open term and the list again through `afterRun`.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { notifications } from "@mantine/notifications";
import {
  generateAllGlossaryDefinitions,
  generateGlossaryRelationships,
  type RelatedToReview,
} from "../../api/glossary";

export function useGlossaryBulkGenerate({
  domains,
  setError,
  setReview,
  afterRun,
}: {
  domains: ReadonlySet<string> | null;
  setError: (message: string) => void;
  /** The Related to pairs the relationship drafts left for the steward to resolve. */
  setReview: (review: RelatedToReview[]) => void;
  afterRun: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [generatingDefinitions, setGeneratingDefinitions] = useState(false);
  const [generatingRelationships, setGeneratingRelationships] = useState(false);

  const generateDefinitions = async () => {
    setGeneratingDefinitions(true);
    setError("");
    try {
      const { generated, tables_without_samples } = await generateAllGlossaryDefinitions(domains);
      notifications.show({
        color: "green",
        message: t("glossaryTab.definitionsGenerated", { count: generated }),
      });
      // REQ-1387: name the tables the drafts read no samples from; it stays until dismissed.
      if (tables_without_samples.length > 0)
        notifications.show({
          color: "yellow",
          autoClose: false,
          message: t("glossaryTab.tablesWithoutSamples", {
            tables: tables_without_samples.join(", "),
          }),
        });
      await afterRun();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setGeneratingDefinitions(false);
    }
  };

  const generateRelationships = async () => {
    setGeneratingRelationships(true);
    setError("");
    try {
      const { added, review } = await generateGlossaryRelationships(domains);
      notifications.show({
        color: "green",
        message: t("glossaryTab.relationshipsGenerated", { count: added }),
      });
      setReview(review);
      await afterRun();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setGeneratingRelationships(false);
    }
  };

  return {
    generating: generatingDefinitions || generatingRelationships,
    generateDefinitions,
    generateRelationships,
  };
}
