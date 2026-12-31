// Copyright (c) 2026 Kenneth Stott
// Canary: 41c69507-4f6f-4b45-9108-8b7316830838
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a chat asks of its person, over it: a choice (present_choice, REQ-1810), a confirmation and
// a file (REQ-2114).

import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Code,
  FileInput,
  Group,
  Paper,
  Radio,
  Stack,
  Text,
  TextInput,
} from "@mantine/core";
import { GripHorizontal } from "lucide-react";
import type { ChatSession } from "../hooks/useChatSession";
import { WRAP } from "./chatWrap";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { ModalLayout } from "./modal/ModalLayout";

/* REQ-1812: confined WITHIN the chat panel, not the viewport. Must be a DESCENDANT of this
      Box (not a sibling rendered after it closes) — position: absolute anchors against the
      nearest POSITIONED ancestor, and rendering it outside the panel meant its ancestor was
      effectively the document, so it covered the whole app regardless of where the panel was
      docked. A plain overlay Box here, not Mantine's <ModalLayout> (which portals to document.body
      and can't be confined to an arbitrary container at all).
      REQ-1843: anchored to the TOP now, not centered — the newest content (the message the
      choice is usually asking about) sits at the BOTTOM, since REQ-1841's auto-scroll follows
      it there, so a top anchor is the default position least likely to cover it. The backdrop
      is a light scrim (just enough to show something is modal and to catch a click-outside),
      not the near-opaque one before, so anything it does still cover stays legible
      underneath. The drag handle is the escape hatch for whatever that isn't enough for. */
export function ChatChoice({ session }: { session: ChatSession }) {
  const { choiceState, resolveChoice } = session;
  if (choiceState === null) return null;
  return <Choice key={choiceState.id} choiceState={choiceState} resolveChoice={resolveChoice} />;
}

function Choice({
  choiceState,
  resolveChoice,
}: {
  choiceState: NonNullable<ChatSession["choiceState"]>;
  resolveChoice: ChatSession["resolveChoice"];
}) {
  const { t } = useTranslation();
  // REQ-1816: the options recommended arrive selected; clientTools checked each is an option.
  const [choiceDraft, setChoiceDraft] = useState<string[]>(choiceState.recommended ?? []);
  // REQ-1816: the listed options are never exhaustive — every mode also offers a free-text
  // "Something else" escape hatch rather than forcing the user into one of the model's options.
  const OTHER = "__other__";
  const [otherText, setOtherText] = useState("");
  const [yesNoOther, setYesNoOther] = useState(false);
  // REQ-1843: the dialog defaulted to dead center, which reliably covered the very message the
  // choice was ABOUT — reported live for a glossary-update confirmation, where the choice sat
  // directly over the term list it was asking about. Default position moved to the top of the
  // panel (the newest content is at the BOTTOM, since REQ-1841's auto-scroll follows it there),
  // and this offset is the escape hatch for whatever that default still doesn't clear: dragging
  // by the handle bar repositions it anywhere within the panel. Reset to the default (null) for
  // every new question — a drag offset from answering one choice has no reason to apply to the
  // next, unrelated one.
  const [choiceDragOffset, setChoiceDragOffset] = useState<{ x: number; y: number } | null>(null);
  const choiceDragStateRef = useRef<{
    startX: number;
    startY: number;
    origX: number;
    origY: number;
  } | null>(null);
  const onChoiceDragPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    // jsdom (unit tests) has no Pointer Capture implementation; a real browser always does.
    e.currentTarget.setPointerCapture?.(e.pointerId);
    choiceDragStateRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      origX: choiceDragOffset?.x ?? 0,
      origY: choiceDragOffset?.y ?? 0,
    };
  };
  const onChoiceDragPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = choiceDragStateRef.current;
    if (!drag) return;
    setChoiceDragOffset({
      x: drag.origX + (e.clientX - drag.startX),
      y: drag.origY + (e.clientY - drag.startY),
    });
  };
  const onChoiceDragPointerUp = () => {
    choiceDragStateRef.current = null;
  };
  return (
    <Box
      data-testid="chat-panel-choice-modal"
      style={{
        position: "absolute",
        inset: 0,
        display: "flex",
        alignItems: "flex-start",
        justifyContent: "center",
        padding: "var(--mantine-spacing-md)",
        background: "rgba(0, 0, 0, 0.12)",
        zIndex: 20,
      }}
      onClick={(e) => {
        // Closed without choosing: an answer of its own, recorded and sent as such.
        if (e.target === e.currentTarget) resolveChoice(null);
      }}
    >
      <Paper
        shadow="md"
        radius="md"
        p="md"
        withBorder
        style={{
          maxWidth: "90%",
          width: 340,
          transform: choiceDragOffset
            ? `translate(${choiceDragOffset.x}px, ${choiceDragOffset.y}px)`
            : undefined,
        }}
      >
        <Group
          justify="center"
          mb="xs"
          data-testid="chat-panel-choice-modal-drag-handle"
          onPointerDown={onChoiceDragPointerDown}
          onPointerMove={onChoiceDragPointerMove}
          onPointerUp={onChoiceDragPointerUp}
          onPointerCancel={onChoiceDragPointerUp}
          style={{ cursor: "grab", touchAction: "none", margin: "-8px -8px 4px" }}
        >
          <GripHorizontal size={16} color="var(--mantine-color-dimmed)" />
        </Group>
        <Text fw={600} size="sm" mb="sm">
          {choiceState.question}
        </Text>

        {choiceState.mode === "yes_no" &&
          (yesNoOther ? (
            <Stack gap="sm">
              <TextInput
                placeholder={t("chatPanel.typeAnswer")}
                value={otherText}
                onChange={(e) => setOtherText(e.currentTarget.value)}
                autoFocus
              />
              <Group justify="flex-start">
                <Button
                  disabled={!otherText.trim()}
                  onClick={() => resolveChoice(otherText.trim())}
                >
                  {t("chatPanel.submit")}
                </Button>
                <Button variant="subtle" size="xs" onClick={() => setYesNoOther(false)}>
                  {t("chatPanel.backToYesNo")}
                </Button>
              </Group>
            </Stack>
          ) : (
            <Group justify="flex-start">
              <Button onClick={() => resolveChoice(true)}>{t("chatPanel.yes")}</Button>
              <Button variant="default" onClick={() => resolveChoice(false)}>
                {t("chatPanel.no")}
              </Button>
              <Button variant="subtle" size="xs" onClick={() => setYesNoOther(true)}>
                {t("chatPanel.typeSomethingElse")}
              </Button>
            </Group>
          ))}

        {choiceState.mode === "single" && (
          <Stack gap="sm">
            <Radio.Group value={choiceDraft[0] ?? ""} onChange={(v) => setChoiceDraft([v])}>
              <Stack gap={6} mt="xs">
                {choiceState.options?.map((opt) => (
                  <Radio key={opt} value={opt} label={opt} />
                ))}
                <Radio value={OTHER} label={t("chatPanel.typeSomethingElse")} />
              </Stack>
            </Radio.Group>
            {choiceDraft[0] === OTHER && (
              <TextInput
                placeholder={t("chatPanel.typeAnswer")}
                value={otherText}
                onChange={(e) => setOtherText(e.currentTarget.value)}
                autoFocus
              />
            )}
            <Group justify="flex-start">
              <Button
                disabled={!choiceDraft[0] || (choiceDraft[0] === OTHER && !otherText.trim())}
                onClick={() =>
                  resolveChoice(choiceDraft[0] === OTHER ? otherText.trim() : choiceDraft[0])
                }
              >
                {t("chatPanel.submit")}
              </Button>
            </Group>
          </Stack>
        )}

        {choiceState.mode === "multi" && (
          <Stack gap="sm">
            <Checkbox.Group value={choiceDraft} onChange={setChoiceDraft}>
              <Stack gap={6} mt="xs">
                {choiceState.options?.map((opt) => (
                  <Checkbox key={opt} value={opt} label={opt} />
                ))}
                <Checkbox value={OTHER} label={t("chatPanel.typeSomethingElse")} />
              </Stack>
            </Checkbox.Group>
            {choiceDraft.includes(OTHER) && (
              <TextInput
                placeholder={t("chatPanel.typeAnswer")}
                value={otherText}
                onChange={(e) => setOtherText(e.currentTarget.value)}
                autoFocus
              />
            )}
            <Group justify="flex-start">
              <Button
                onClick={() => {
                  const rest = choiceDraft.filter((v) => v !== OTHER);
                  const extra =
                    choiceDraft.includes(OTHER) && otherText.trim() ? [otherText.trim()] : [];
                  resolveChoice([...rest, ...extra]);
                }}
              >
                {t("chatPanel.submit")}
              </Button>
            </Group>
          </Stack>
        )}
      </Paper>
    </Box>
  );
}

/** The dialogs a chat opens: a change to confirm, and a file to choose. */
export function ChatDialogs({
  session,
  polly = false,
}: {
  session: ChatSession;
  /** They are Polly's own, drawn over her panel. */
  polly?: boolean;
}) {
  const { t } = useTranslation();
  const { confirmState, resolveConfirm, filePrompt, resolveFile } = session;
  const [chosenFile, setChosenFile] = useState<File | null>(null);
  const answerFile = (file: File | null) => {
    setChosenFile(null);
    resolveFile(file);
  };
  return (
    <>
      <ModalLayout
        opened={confirmState !== null}
        onClose={() => resolveConfirm(false)}
        title={confirmState?.title}
        polly={polly}
      >
        <FormLayout>
          {confirmState?.refused !== undefined && (
            <FormField size="full">
              <Alert color="yellow" data-testid="chat-confirm-refused" style={WRAP}>
                {confirmState.refused}
              </Alert>
            </FormField>
          )}
          <FormField size="full">
            <Text size="sm">{confirmState?.message}</Text>
          </FormField>
          {confirmState?.detail !== undefined && (
            <FormField size="full">
              <Code block data-testid="chat-confirm-detail" style={WRAP}>
                {confirmState.detail}
              </Code>
            </FormField>
          )}
          <FormFooter
            onCancel={() => resolveConfirm(false)}
            action={<Button onClick={() => resolveConfirm(true)}>{t("chatPanel.confirm")}</Button>}
          />
        </FormLayout>
      </ModalLayout>

      <ModalLayout
        opened={filePrompt !== null}
        onClose={() => answerFile(null)}
        title={filePrompt}
        polly={polly}
      >
        <FormLayout>
          <FormField size="full">
            <FileInput
              label={t("chatPanel.chooseFile")}
              data-testid="chat-choose-file"
              value={chosenFile}
              onChange={setChosenFile}
            />
          </FormField>
          <FormFooter
            onCancel={() => answerFile(null)}
            action={
              <Button
                data-changes="true"
                data-testid="chat-choose-file-send"
                disabled={chosenFile === null}
                onClick={() => answerFile(chosenFile)}
              >
                {t("chatPanel.send")}
              </Button>
            }
          />
        </FormLayout>
      </ModalLayout>
    </>
  );
}
