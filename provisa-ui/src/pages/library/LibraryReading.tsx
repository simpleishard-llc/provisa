// Copyright (c) 2026 Kenneth Stott
// Canary: 8a3d61f4-2c9e-4b07-9f5a-d71e0c4b6a92
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-19): how a PDF's or plain text's structure was read, on its
// detail panel, and a steward's correction of its reading profile, which replaces the profile until the file changes.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Button, Group, NumberInput, Stack, Text, TextInput } from "@mantine/core";
import { SlidersHorizontal, Trash2 } from "lucide-react";
import {
  correctReadingProfile,
  type HeadingStyle,
  type LibraryReading,
  type ReadingProfile,
  type ReadingSpan,
} from "../../api/referenceLibrary";
import { Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { CreateButton } from "../../components/CreateButton";

/** Every style field a level's profile answers yes or no. */
const FLAGS = ["bold", "italic", "caps", "alone", "lead"] as const;
type Flag = (typeof FLAGS)[number];
/** The ones each format carries: the server refuses a level naming another's. */
const PDF_FLAGS: readonly Flag[] = ["bold", "italic", "caps"];
const TEXT_FLAGS: readonly Flag[] = ["caps", "alone", "lead"];

/** The media type whose profile is placed by line and names plain text's cues. */
const PLAIN_TEXT = "text/plain";

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** One heading level's style, said in words: "14 pt, bold, all capitals". */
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
      style.underline ? t("referenceLibrary.readingUnderlined", { mark: style.underline }) : null,
      style.words !== undefined ? t("referenceLibrary.readingWords", { words: style.words }) : null,
      style.numbered ? t("referenceLibrary.readingNumbered", { form: style.numbered }) : null,
      style.font ? t("referenceLibrary.readingFont", { font: style.font }) : null,
    ]
      .filter(Boolean)
      .join(", ");
}

/** How a PDF's or plain text's structure was read: what decided it, who decided its profile, and the profile. */
export function ReadingSummary({ reading }: { reading: LibraryReading }) {
  const { t } = useTranslation();
  const words = useStyleWords();
  const held = reading.profile;
  const profile = held?.profile ?? null;
  const span = (key: string, where: ReadingSpan | null) => {
    if (!where) return t(`${key}None`);
    return "first_line" in where
      ? t(`${key}Lines`, { first: where.first_line, last: where.last_line })
      : t(key, { first: where.first_page, last: where.last_page });
  };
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
type Ends = [number | "", number | ""];

interface LevelDraft extends Record<Flag, FlagChoice> {
  size: number | "";
  numbered: string;
  font: string;
  underline: "" | "=" | "-";
  words: number | "";
}

interface Draft {
  contents: Ends;
  index: Ends;
  levels: LevelDraft[];
}

const BLANK_LEVEL: LevelDraft = {
  size: "",
  bold: "",
  italic: "",
  caps: "",
  alone: "",
  lead: "",
  numbered: "",
  font: "",
  underline: "",
  words: "",
};

function flagChoice(value: boolean | undefined): FlagChoice {
  return value === undefined ? "" : value ? "yes" : "no";
}

function draftOf(profile: ReadingProfile | null): Draft {
  const ends = (where: ReadingSpan | null | undefined): Ends => {
    if (!where) return ["", ""];
    return "first_line" in where
      ? [where.first_line, where.last_line]
      : [where.first_page, where.last_page];
  };
  return {
    contents: ends(profile?.contents),
    index: ends(profile?.index),
    levels: (profile?.levels ?? []).map((l) => ({
      size: l.size ?? "",
      bold: flagChoice(l.bold),
      italic: flagChoice(l.italic),
      caps: flagChoice(l.caps),
      alone: flagChoice(l.alone),
      lead: flagChoice(l.lead),
      numbered: l.numbered ?? "",
      font: l.font ?? "",
      underline: l.underline ?? "",
      words: l.words ?? "",
    })),
  };
}

function profileOf(draft: Draft, byLine: boolean): ReadingProfile {
  const span = ([from, to]: Ends): ReadingSpan | null => {
    if (from === "" && to === "") return null;
    const first = Number(from === "" ? to : from);
    const last = Number(to === "" ? from : to);
    return byLine ? { first_line: first, last_line: last } : { first_page: first, last_page: last };
  };
  return {
    contents: span(draft.contents),
    index: span(draft.index),
    levels: draft.levels.map((l) => {
      const style: HeadingStyle = {};
      if (l.size !== "") style.size = Number(l.size);
      for (const f of FLAGS) if (l[f] !== "") style[f] = l[f] === "yes";
      if (l.numbered.trim()) style.numbered = l.numbered.trim();
      if (l.font.trim()) style.font = l.font.trim();
      if (l.underline !== "") style.underline = l.underline;
      if (l.words !== "") style.words = Number(l.words);
      return style;
    }),
  };
}

/** A steward's correction of a reading profile, in a dialog: a PDF's by page and type style, a
 * plain text's by line and the cues it carries. */
export function CorrectReadingProfile({
  documentId,
  mediaType,
  reading,
  onCorrected,
}: {
  documentId: number;
  mediaType: string;
  reading: LibraryReading;
  onCorrected: (reading: LibraryReading) => void;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const [draft, setDraft] = useState<Draft>(() => draftOf(reading.profile?.profile ?? null));
  const [problem, setProblem] = useState("");
  const text = mediaType === PLAIN_TEXT;
  const underlineOptions = [
    { value: "", label: t("referenceLibrary.readingAny") },
    { value: "=", label: t("referenceLibrary.readingUnderlineRow", { mark: "=" }) },
    { value: "-", label: t("referenceLibrary.readingUnderlineRow", { mark: "-" }) },
  ];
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
  const setEnd = (key: "contents" | "index", at: 0 | 1, value: number | "") =>
    setDraft((d) => {
      const next: Ends = [...d[key]];
      next[at] = value;
      return { ...d, [key]: next };
    });
  const wholeNumber = (value: string | number): number | "" => (value === "" ? "" : Number(value));

  const close = () => {
    setOpened(false);
    setProblem("");
  };
  const save = async () => {
    setProblem("");
    try {
      const corrected = await correctReadingProfile(documentId, profileOf(draft, text));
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
            {t(
              text
                ? "referenceLibrary.readingCorrectIntroText"
                : "referenceLibrary.readingCorrectIntro",
            )}
          </Text>
          {(["contents", "index"] as const).map((key) => (
            <FieldGroup row key={key}>
              <FormField size="short">
                <NumberInput
                  label={t(
                    `referenceLibrary.${text ? "readingFirstLine" : "readingFirstPage"}_${key}`,
                  )}
                  data-testid={`reflib-reading-${key}-first`}
                  min={1}
                  allowDecimal={false}
                  allowNegative={false}
                  value={draft[key][0]}
                  onChange={(v) => setEnd(key, 0, wholeNumber(v))}
                />
              </FormField>
              <FormField size="short">
                <NumberInput
                  label={t(
                    `referenceLibrary.${text ? "readingLastLine" : "readingLastPage"}_${key}`,
                  )}
                  data-testid={`reflib-reading-${key}-last`}
                  min={1}
                  allowDecimal={false}
                  allowNegative={false}
                  value={draft[key][1]}
                  onChange={(v) => setEnd(key, 1, wholeNumber(v))}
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
                  {text ? (
                    <NumberInput
                      label={t("referenceLibrary.readingWordsLabel")}
                      data-testid={`reflib-reading-level-${i + 1}-words`}
                      min={1}
                      allowDecimal={false}
                      allowNegative={false}
                      value={level.words}
                      onChange={(v) => setLevel(i, { words: wholeNumber(v) })}
                    />
                  ) : (
                    <NumberInput
                      label={t("referenceLibrary.readingSizeLabel")}
                      data-testid={`reflib-reading-level-${i + 1}-size`}
                      min={1}
                      decimalScale={1}
                      allowNegative={false}
                      value={level.size}
                      onChange={(v) => setLevel(i, { size: v === "" ? "" : Number(v) })}
                    />
                  )}
                </FormField>
                {(text ? TEXT_FLAGS : PDF_FLAGS).map((f) => (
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
                  {text ? (
                    <Select
                      label={t("referenceLibrary.readingUnderlineLabel")}
                      data-testid={`reflib-reading-level-${i + 1}-underline`}
                      data={underlineOptions}
                      value={level.underline}
                      allowDeselect={false}
                      onChange={(v) =>
                        setLevel(i, { underline: (v ?? "") as LevelDraft["underline"] })
                      }
                    />
                  ) : (
                    <TextInput
                      label={t("referenceLibrary.readingFontLabel")}
                      data-testid={`reflib-reading-level-${i + 1}-font`}
                      value={level.font}
                      onChange={(e) => setLevel(i, { font: e.currentTarget.value })}
                    />
                  )}
                </FormField>
              </FieldGroup>
            </Stack>
          ))}
          <Group>
            <CreateButton
              variant="subtle"
              size="xs"
              data-testid="reflib-reading-add-level"
              onClick={() => setDraft((d) => ({ ...d, levels: [...d.levels, BLANK_LEVEL] }))}
              label={t("referenceLibrary.readingAddLevel")}
            />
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
