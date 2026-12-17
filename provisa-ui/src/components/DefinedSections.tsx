// Copyright (c) 2026 Kenneth Stott
// Canary: 6b3e9d24-8f1a-4c57-a2d0-e49c7b5f1a38
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2179, REQ-2208, REQ-2281 (amended 2026-12-16): the library sections that define a term, read
// from its Defined tag's citations: on the term's panel and on its entity's. Each is a link to its
// section with the review mark of one whose text changed or is gone. Read only: the sections are
// changed where any tag's citations are, on the term's tags.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Stack, Text } from "@mantine/core";
import { fetchTermDefiningSections, type DefiningSection } from "../api/referenceLibrary";
import { CitationLink, CitationState, type CitationRow } from "./TagCitations";

function row(s: DefiningSection): CitationRow {
  return {
    documentId: s.document_id,
    documentTitle: s.document_title,
    sectionHeading: s.section_heading,
    headingPath: s.heading_path,
    sectionPage: s.section_page,
    state: s.state,
    needsReview: s.needs_review,
  };
}

export function DefinedSections({ termId, testId }: { termId: number; testId: string }) {
  const { t } = useTranslation();
  const [sections, setSections] = useState<DefiningSection[] | null>(null);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    let live = true;
    fetchTermDefiningSections(termId)
      .then((found) => {
        if (!live) return;
        setSections(found);
        setProblem("");
      })
      .catch((e) => live && setProblem(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [termId]);

  if (problem) {
    return (
      <Text size="xs" c="red" data-testid={`${testId}-error`}>
        {problem}
      </Text>
    );
  }
  if (sections === null) {
    return (
      <Text size="xs" c="dimmed">
        {t("tagCitations.definedLoading")}
      </Text>
    );
  }
  if (sections.length === 0) {
    return (
      <Text size="xs" c="dimmed" data-testid={`${testId}-empty`}>
        {t("tagCitations.definedNone")}
      </Text>
    );
  }
  return (
    <Stack gap={4} data-testid={testId}>
      {sections.map((s) => (
        <Text size="xs" component="div" key={s.key} data-testid={`${testId}-${s.key}`}>
          <CitationLink c={row(s)} /> <CitationState c={row(s)} />
        </Text>
      ))}
    </Stack>
  );
}
