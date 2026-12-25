// Copyright (c) 2026 Kenneth Stott
// Canary: 1f7a52c4-6e0b-4d93-8b21-90c3ad5e7f68
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185 (amended 2026-12-24): what came of the last search for a document's terms -- looking,
// how many it found and how many wait for review, none, or why it failed or was not run -- and the
// terms found, each with its state: one in the ontology links to it, one waiting to its place in
// the review queue, which only a caller who may review opens.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Alert, Anchor, Group, Loader, ScrollArea, Stack, Table, Text } from "@mantine/core";
import {
  fetchDocumentTerms,
  type DocumentTerm,
  type DocumentTerms,
  type LibraryDocument,
} from "../../api/referenceLibrary";
import { useScanProgress } from "../../components/admin/useScanProgress";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { entityHref, termReviewHref } from "../../lib/entityHref";

/** How often what came of the search is read again while it may still change, in milliseconds. */
const POLL_MS = 3000;
/** How long after the panel opens, or the document's text changes, a search may still be about to
 * start: it starts in the background once the document is indexed. */
const MAY_START_MS = 120_000;

function useDocumentTerms(doc: LibraryDocument): { came: DocumentTerms | null; problem: string } {
  const [came, setCame] = useState<DocumentTerms | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let live = true;
    let timer: number | undefined;
    const until = Date.now() + MAY_START_MS;
    const read = async () => {
      try {
        const now = await fetchDocumentTerms(doc.id);
        if (!live) return;
        setCame(now);
        setProblem("");
        if (now.state === "running" || Date.now() < until)
          timer = window.setTimeout(() => void read(), POLL_MS);
      } catch (e) {
        if (live) setProblem(e instanceof Error ? e.message : String(e));
      }
    };
    void read();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [doc.id, doc.refreshed_at, doc.replaced_at]);
  return { came, problem };
}

function SearchState({ came }: { came: DocumentTerms }) {
  const { t } = useTranslation();
  const progress = useScanProgress();
  switch (came.state) {
    case "running":
      return (
        <Group gap="xs" wrap="nowrap">
          <Loader size="xs" />
          <Text size="sm">{t("referenceLibrary.termsLooking", { progress: progress(came) })}</Text>
        </Group>
      );
    case "done":
      return (
        <Text size="sm">
          {came.found === 0
            ? t("referenceLibrary.termsNone")
            : t("referenceLibrary.termsFound", { n: came.found })}
        </Text>
      );
    case "failed":
      return (
        <Text size="sm" c="red">
          {t("referenceLibrary.termsFailed", { reason: came.reason })}
        </Text>
      );
    case "not_run":
      return (
        <Text size="sm" c="dimmed">
          {came.reason === null
            ? t("referenceLibrary.termsNotYet")
            : t("referenceLibrary.termsNotRun", { reason: came.reason })}
        </Text>
      );
  }
}

function TermRow({
  found,
  scanId,
  canReview,
}: {
  found: DocumentTerm;
  scanId: number;
  canReview: boolean;
}) {
  const { t } = useTranslation();
  const waiting = t("referenceLibrary.termsWaitingState");
  const term = found.term_id === null ? null : entityHref("term", found.term_id);
  return (
    <Table.Tr data-testid={`reflib-term-${found.name}`}>
      <Table.Td>
        {found.state === "in_ontology" && term !== null ? (
          <Anchor size="sm" component={Link} to={term}>
            {found.name}
          </Anchor>
        ) : (
          <Text size="sm">{found.name}</Text>
        )}
      </Table.Td>
      <Table.Td>
        <Group gap="xs" wrap="wrap">
          {found.state === "in_ontology" && (
            <Text size="sm">{t("referenceLibrary.termsInOntology")}</Text>
          )}
          {found.state === "other_name" && term !== null && (
            <Anchor size="sm" component={Link} to={term}>
              {t("findTerms.proposalSynonym", { term: found.term })}
            </Anchor>
          )}
          {found.draft_id !== null &&
            (canReview ? (
              <Anchor size="sm" component={Link} to={termReviewHref(scanId, found.draft_id)}>
                {waiting}
              </Anchor>
            ) : (
              <Text size="sm" c="dimmed">
                {waiting}
              </Text>
            ))}
        </Group>
      </Table.Td>
    </Table.Tr>
  );
}

export function DocumentTermsFound({
  doc,
  canReview,
}: {
  doc: LibraryDocument;
  canReview: boolean;
}) {
  const { t } = useTranslation();
  const { came, problem } = useDocumentTerms(doc);
  // REQ-2367: the terms draw a page at a time; reading them again keeps the page shown.
  const page = useListPage(came?.terms ?? [], "reflib-terms", { of: doc.id });
  if (problem) return <Alert color="red">{problem}</Alert>;
  if (came === null) return <Loader size="xs" />;
  const scanId = came.scan_id;
  const waiting = t("referenceLibrary.termsWaiting", { n: came.waiting });
  return (
    <Stack gap="xs" data-testid="reflib-terms" data-state={came.state}>
      <Group gap="md" wrap="wrap">
        <SearchState came={came} />
        {came.waiting > 0 &&
          (canReview && scanId !== null ? (
            <Anchor
              size="sm"
              component={Link}
              to={termReviewHref(scanId)}
              data-testid="reflib-terms-review"
            >
              {waiting}
            </Anchor>
          ) : (
            <Text size="sm">{waiting}</Text>
          ))}
      </Group>
      {scanId !== null && came.terms.length > 0 && (
        <div>
          <ScrollArea.Autosize mah={280}>
            <Table data-testid="reflib-terms-list">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t("referenceLibrary.citedByTerm")}</Table.Th>
                  <Table.Th>{t("referenceLibrary.fieldStatus")}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {page.rows.map((found) => (
                  <TermRow
                    key={`${found.name}-${found.term_id}-${found.draft_id}`}
                    found={found}
                    scanId={scanId}
                    canReview={canReview}
                  />
                ))}
              </Table.Tbody>
            </Table>
          </ScrollArea.Autosize>
          <ListPager state={page.state} />
        </div>
      )}
    </Stack>
  );
}
