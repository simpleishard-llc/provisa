// Copyright (c) 2026 Kenneth Stott
// Canary: 8a3d61f4-2c9e-4b07-9f5a-d71e0c4b6a92
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-19): how a PDF's structure was read, on its detail panel, and a
// steward's correction of its reading profile, which replaces the profile until the file changes.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Button, Group, NumberInput, Stack, Text, TextInput } from "@mantine/core";
import { Plus, SlidersHorizontal, Trash2 } from "lucide-react";
import {
  correctReadingProfile,
  type HeadingStyle,
  type LibraryReading,
  type PageSpan,
  type ReadingProfile,
} from "../../api/referenceLibrary";
import { Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ModalLayout } from "../../components/modal/ModalLayout";

const FLAGS = ["bold", "italic", "caps"] as const;
type Flag = (typeof FLAGS)[number];

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** One heading level's style, said in words: "size 14, bold, all capitals". */
function useStyleWords(): (style: HeadingStyle) => string {
  const { t } = useTranslation();
  return (style) =>
    [
      style.size !== undefined ? t("referenceLibrary.readingSize", { size: style.size }) : null,
      ...FLAGS.map((f) =>
        style[f] === undefined
          ? null
          : t(style[f] ? `referenceLibrary.readingFlag_${f}` : `referenceLibrary.readingNot_${f}`),
      ),
      style.numbered ? t("referenceLibrary.readingNumbered", { form: style.numbered }) : null,
      style.font ? t("referenceLibrary.readingFont", { font: style.font }) : null,
    ]
      .filter(Boolean)
      .join(", ");
}

/** How a PDF's structure was read: what decided it, who decided its profile, and the profile. */
export function ReadingSummary({ reading }: { reading: LibraryReading }) {
  const { t } = useTranslation();
  const words = useStyleWords();
  const held = reading.profile;
  const profile = held?.profile ?? null;
  const span = (key: string, pages: PageSpan | null) =>
    pages ? t(key, { first: pages.first_page, last: pages.last_page }) : t(`${key}None`);
  return (
    <Stack gap={2} data-testid="reflib-reading">
      <Text size="sm" data-testid="reflib-reading-structure">
        {t(`referenceLibrary.readingStructure_${reading.structure}`)}
      </Text>
      {held?.source === "model" && held.model && (
        <Text size="xs" c="dimmed" data-testid="reflib-reading-source">
          {t("referenceLibrary.readingByModel", { model: held.model })}
        </Text>
      )}
      {held?.source === "steward" && (
        <Text size="xs" c="dimmed" data-testid="reflib-reading-source">
          {held.by
            ? t("referenceLibrary.readingBySteward", { by: held.by })
            : t("referenceLibrary.readingByASteward")}
        </Text>
      )}
      {held?.refused && (
        <Text size="xs" c="orange" data-testid="reflib-reading-refused">
          {t("referenceLibrary.readingRefused", { reason: held.refused })}
        </Text>
      )}
      {profile && (
        <Stack gap={0} data-testid="reflib-reading-profile">
          <Text size="xs">{span("referenceLibrary.readingContents", profile.contents)}</Text>
          <Text size="xs">{span("referenceLibrary.readingIndex", profile.index)}</Text>
          {profile.levels.map((level, i) => (
            <Text size="xs" key={i}>
              {t("referenceLibrary.readingLevel", { level: i + 1, style: words(level) })}
            </Text>
          ))}
        </Stack>
      )}
    </Stack>
  );
}

type FlagChoice = "" | "yes" | "no";

interface LevelDraft {
  size: number | "";
  bold: FlagChoice;
  italic: FlagChoice;
  caps: FlagChoice;
  numbered: string;
  font: string;
}

interface Draft {
  contents: [number | "", number | ""];
  index: [number | "", number | ""];
  levels: LevelDraft[];
}

const BLANK_LEVEL: LevelDraft = {
  size: "",
  bold: "",
  italic: "",
  caps: "",
  numbered: "",
  font: "",
};

function flagChoice(value: boolean | undefined): FlagChoice {
  return value === undefined ? "" : value ? "yes" : "no";
}

function draftOf(profile: ReadingProfile | null): Draft {
  const pages = (p: PageSpan | null | undefined): [number | "", number | ""] =>
    p ? [p.first_page, p.last_page] : ["", ""];
  return {
    contents: pages(profile?.contents),
    index: pages(profile?.index),
    levels: (profile?.levels ?? []).map((l) => ({
      size: l.size ?? "",
      bold: flagChoice(l.bold),
      italic: flagChoice(l.italic),
      caps: flagChoice(l.caps),
      numbered: l.numbered ?? "",
      font: l.font ?? "",
    })),
  };
}

function profileOf(draft: Draft): ReadingProfile {
  const pages = ([first, last]: [number | "", number | ""]): PageSpan | null =>
    first === "" && last === ""
      ? null
      : {
          first_page: Number(first === "" ? last : first),
          last_page: Number(last === "" ? first : last),
        };
  return {
    contents: pages(draft.contents),
    index: pages(draft.index),
    levels: draft.levels.map((l) => {
      const style: HeadingStyle = {};
      if (l.size !== "") style.size = Number(l.size);
      for (const f of FLAGS) if (l[f] !== "") style[f] = l[f] === "yes";
      if (l.numbered.trim()) style.numbered = l.numbered.trim();
      if (l.font.trim()) style.font = l.font.trim();
      return style;
    }),
  };
}

/** A steward's correction of a PDF's reading profile, in a dialog. */
export function CorrectReadingProfile({
  documentId,
  reading,
  onCorrected,
}: {
  documentId: number;
  reading: LibraryReading;
  onCorrected: (reading: LibraryReading) => void;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const [draft, setDraft] = useState<Draft>(() => draftOf(reading.profile?.profile ?? null));
  const [problem, setProblem] = useState("");
  const flagOptions = [
    { value: "", label: t("referenceLibrary.readingAny") },
    { value: "yes", label: t("referenceLibrary.readingYes") },
    { value: "no", label: t("referenceLibrary.readingNo") },
  ];

  const setLevel = (i: number, change: Partial<LevelDraft>) =>
    setDraft((d) => ({
      ...d,
      levels: d.levels.map((l, k) => (k === i ? { ...l, ...change } : l)),
    }));
  const setPages = (key: "contents" | "index", at: 0 | 1, value: number | "") =>
    setDraft((d) => {
      const next: [number | "", number | ""] = [...d[key]];
      next[at] = value;
      return { ...d, [key]: next };
    });
  const pageValue = (value: string | number): number | "" => (value === "" ? "" : Number(value));

  const close = () => {
    setOpened(false);
    setProblem("");
  };
  const save = async () => {
    setProblem("");
    try {
      const corrected = await correctReadingProfile(documentId, profileOf(draft));
      onCorrected(corrected.reading);
      setOpened(false);
    } catch (e) {
      setProblem(message(e));
    }
  };

  return (
    <>
      <Group>
        <Button
          variant="default"
          size="xs"
          leftSection={<SlidersHorizontal size={14} />}
          data-testid="reflib-reading-correct"
          onClick={() => {
            setDraft(draftOf(reading.profile?.profile ?? null));
            setOpened(true);
          }}
        >
          {t("referenceLibrary.readingCorrect")}
        </Button>
      </Group>
      <ModalLayout
        opened={opened}
        onClose={close}
        title={t("referenceLibrary.readingCorrect")}
        data-testid="reflib-reading-dialog"
      >
        <FormLayout>
          <Text size="sm" c="dimmed">
            {t("referenceLibrary.readingCorrectIntro")}
          </Text>
          {(["contents", "index"] as const).map((key) => (
            <FieldGroup row key={key}>
              <FormField size="short">
                <NumberInput
                  label={t(`referenceLibrary.readingFirstPage_${key}`)}
                  data-testid={`reflib-reading-${key}-first`}
                  min={1}
                  allowDecimal={false}
                  allowNegative={false}
                  value={draft[key][0]}
                  onChange={(v) => setPages(key, 0, pageValue(v))}
                />
              </FormField>
              <FormField size="short">
                <NumberInput
                  label={t(`referenceLibrary.readingLastPage_${key}`)}
                  data-testid={`reflib-reading-${key}-last`}
                  min={1}
                  allowDecimal={false}
                  allowNegative={false}
                  value={draft[key][1]}
                  onChange={(v) => setPages(key, 1, pageValue(v))}
                />
              </FormField>
            </FieldGroup>
          ))}
          {draft.levels.map((level, i) => (
            <Stack key={i} gap={4} data-testid={`reflib-reading-level-${i + 1}`}>
              <Group justify="space-between">
                <Text size="sm" fw={500}>
                  {t("referenceLibrary.readingLevelHeading", { level: i + 1 })}
                </Text>
                <ActionIcon
                  color="red"
                  variant="subtle"
                  aria-label={t("referenceLibrary.readingRemoveLevel", { level: i + 1 })}
                  data-testid={`reflib-reading-level-${i + 1}-remove`}
                  onClick={() =>
                    setDraft((d) => ({ ...d, levels: d.levels.filter((_, k) => k !== i) }))
                  }
                >
                  <Trash2 size={14} />
                </ActionIcon>
              </Group>
              <FieldGroup row>
                <FormField size="short">
                  <NumberInput
                    label={t("referenceLibrary.readingSizeLabel")}
                    data-testid={`reflib-reading-level-${i + 1}-size`}
                    min={1}
                    decimalScale={1}
                    allowNegative={false}
                    value={level.size}
                    onChange={(v) => setLevel(i, { size: v === "" ? "" : Number(v) })}
                  />
                </FormField>
                {FLAGS.map((f: Flag) => (
                  <FormField size="short" key={f}>
                    <Select
                      label={t(`referenceLibrary.readingFlagLabel_${f}`)}
                      data-testid={`reflib-reading-level-${i + 1}-${f}`}
                      data={flagOptions}
                      value={level[f]}
                      allowDeselect={false}
                      onChange={(v) => setLevel(i, { [f]: (v ?? "") as FlagChoice })}
                    />
                  </FormField>
                ))}
              </FieldGroup>
              <FieldGroup row>
                <FormField size="medium">
                  <TextInput
                    label={t("referenceLibrary.readingNumberedLabel")}
                    placeholder="1.2"
                    data-testid={`reflib-reading-level-${i + 1}-numbered`}
                    value={level.numbered}
                    onChange={(e) => setLevel(i, { numbered: e.currentTarget.value })}
                  />
                </FormField>
                <FormField size="medium">
                  <TextInput
                    label={t("referenceLibrary.readingFontLabel")}
                    data-testid={`reflib-reading-level-${i + 1}-font`}
                    value={level.font}
                    onChange={(e) => setLevel(i, { font: e.currentTarget.value })}
                  />
                </FormField>
              </FieldGroup>
            </Stack>
          ))}
          <Group>
            <Button
              variant="subtle"
              size="xs"
              leftSection={<Plus size={14} />}
              data-testid="reflib-reading-add-level"
              onClick={() => setDraft((d) => ({ ...d, levels: [...d.levels, BLANK_LEVEL] }))}
            >
              {t("referenceLibrary.readingAddLevel")}
            </Button>
          </Group>
          <FormFooter
            onSave={save}
            onCancel={close}
            problem={problem || undefined}
            saveProps={{ "data-testid": "reflib-reading-save" }}
          />
        </FormLayout>
      </ModalLayout>
    </>
  );
}
