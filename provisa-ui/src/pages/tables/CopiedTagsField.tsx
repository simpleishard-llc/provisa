// Copyright (c) 2026 Kenneth Stott
// Canary: 662fe484-d9ca-4cb9-a586-c536147f2394
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1375 (amended 2026-12-30): the tags a save copies to the columns it derives, shown before it
// is saved, each with the columns it is copied from; the person may take any of them off there.

import { Button, Checkbox, Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { FormChecks, FormField, LabelWithHelp } from "../../components/form/FormLayout";
import type { CopiedTag, DeclinedTag } from "../../types/admin";

const DOCS = "admin/#copying-a-tag-to-derived-columns";

const same = (a: DeclinedTag, b: DeclinedTag) => a.column === b.column && a.tagId === b.tagId;

/** The columns a tag is copied from, as they are named to this reader. */
function useSources() {
  const { t } = useTranslation();
  return (tag: CopiedTag) =>
    [...tag.sources, ...(tag.hidden > 0 ? [t("copiedTags.hidden")] : [])].join(", ");
}

/** Each tag the save copies, ticked unless it is among those `declined`: the fields of a form. */
export function CopiedTagsField({
  tags,
  problem,
  declined,
  onChange,
}: {
  tags: CopiedTag[];
  /** Why they cannot be told: a definition that does not parse yet, say. */
  problem: string | null;
  declined: DeclinedTag[];
  onChange: (declined: DeclinedTag[]) => void;
}) {
  const { t } = useTranslation();
  const sources = useSources();
  if (problem !== null)
    return (
      <FormField size="full">
        <Text size="sm" c="orange" data-testid="copied-tags-problem">
          {t("copiedTags.failed", { error: problem })}
        </Text>
      </FormField>
    );
  if (tags.length === 0) return null;
  return (
    <>
      <FormField size="full" data-testid="copied-tags">
        <Text component="div" size="sm" fw={500}>
          <LabelWithHelp label={t("copiedTags.title")} help={t("copiedTags.help")} docs={DOCS} />
        </Text>
      </FormField>
      <FormChecks column role="group" aria-label={t("copiedTags.title")}>
        {tags.map((tag) => {
          const named = { column: tag.column, tagId: tag.tagId };
          const told = { tag: tag.tagId, column: tag.column, sources: sources(tag) };
          return (
            <Checkbox
              key={`${tag.column} ${tag.tagId}`}
              size="sm"
              label={t(told.sources ? "copiedTags.from" : "copiedTags.ofEntity", told)}
              checked={!declined.some((d) => same(d, named))}
              onChange={(e) =>
                onChange([
                  ...declined.filter((d) => !same(d, named)),
                  ...(e.currentTarget.checked ? [] : [named]),
                ])
              }
              data-testid={`copied-tag-${tag.column}-${tag.tagId}`}
            />
          );
        })}
      </FormChecks>
    </>
  );
}

/** On a section that does not list them: that there are some, and the way to them. */
export function CopiedTagsLine({ count, onReview }: { count: number; onReview: () => void }) {
  const { t } = useTranslation();
  if (count === 0) return null;
  return (
    <Group gap="xs" data-testid="copied-tags-line">
      <Text size="sm">{t("copiedTags.summary", { n: count })}</Text>
      <Button variant="subtle" size="compact-sm" onClick={onReview}>
        {t("copiedTags.review")}
      </Button>
    </Group>
  );
}

/** Under a saved column's tags: those it was given, and of which columns. */
export function CopiedTagsNote({
  tags,
  column,
}: {
  /** The table's; null: not told to this reader. */
  tags: CopiedTag[] | null | undefined;
  column: string;
}) {
  const { t } = useTranslation();
  const sources = useSources();
  return (tags ?? [])
    .filter((tag) => tag.column === column)
    .map((tag) => (
      <Text key={tag.tagId} size="xs" c="dimmed" data-testid={`copied-tag-note-${column}`}>
        {t("copiedTags.was", { tag: tag.tagId, sources: sources(tag) })}
      </Text>
    ));
}
