// Copyright (c) 2026 Kenneth Stott
// Canary: cdfb0c96-7c13-4a40-acfd-e66f12ae7cdf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the widgets a question is asked with. A page with a question box draws at its foot the
// domains, the role and the settings whose blocks say so (`in_box`); any other stands in a row.

import { useState, type ReactNode } from "react";
import {
  Anchor,
  Button,
  Checkbox,
  Group,
  Menu,
  Paper,
  Popover,
  Stack,
  Switch,
  Text,
  Textarea,
} from "@mantine/core";
import { ArrowUp, ChevronDown } from "lucide-react";
import { Trans, useTranslation } from "react-i18next";
import type { AgentBlock, AgentPageLayout, AgentValue } from "../../api/agents";
import { HelpBubble } from "../../components/HelpBubble";
import { MultiSelect } from "../../components/MultiSelect";
import { NavBarDomainList } from "../../components/NavBarDomainList";
import { RoleSelector } from "../../components/RoleSelector";
import { ShortcutActionIcon } from "../../components/shortcut/ShortcutButton";
import { shortcutLabel } from "../../components/shortcut/shortcuts";
import { Tip } from "../../components/Tip";
import type { BlockProps } from "./AgentBlocks";
import { given, questionWith, readable } from "./agentPage";
import { LANGUAGE_NAMES } from "./languages";
import { TypedValueInput } from "./TypedValueInput";
import { Written } from "./Written";

type Setting = AgentPageLayout["settings"][number];

/** How to put a question well, in the reader's language: guidance whose block gives none. */
function HowToAsk() {
  const { t } = useTranslation();
  return (
    <Stack gap="sm">
      <Text size="sm">{t("nlPage.guideDesc")}</Text>
      <Stack component="ul" gap={4} m={0} style={{ paddingInlineStart: 18 }}>
        <Text component="li" size="sm">
          <Trans
            i18nKey="nlPage.guideRuleNames"
            t={t}
            values={{ entity: "Orders", synonym: "purchases" }}
          />
        </Text>
        <Text component="li" size="sm">
          {t("nlPage.guideRuleFilters")}
        </Text>
        <Text component="li" size="sm">
          {t("nlPage.guideRuleSchema")}
        </Text>
      </Stack>
    </Stack>
  );
}

export function GuidanceBlock({ block }: BlockProps) {
  const { t } = useTranslation();
  const text = String(block.parameters.text);
  const words = text === "" ? <HowToAsk /> : <Written text={text} />;
  if (block.parameters.folded !== true) return words;
  return (
    <Popover width={420} position="bottom-start" withinPortal shadow="md">
      <Popover.Target>
        <Anchor component="button" type="button" size="sm" data-testid="agent-guidance-toggle">
          {t("nlPage.guideTitle")}
        </Anchor>
      </Popover.Target>
      <Popover.Dropdown data-testid="agent-guidance">{words}</Popover.Dropdown>
    </Popover>
  );
}

/** A list chosen from, as a chip that says how many of it are and opens it. */
function ListChip({
  label,
  chosen,
  total,
  disabled,
  testId,
  children,
}: {
  label: string;
  chosen: number;
  total: number;
  disabled: boolean;
  testId: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <Menu position="bottom-start" withinPortal transitionProps={{ duration: 0 }}>
      <Menu.Target>
        <Button
          variant="default"
          size="compact-sm"
          radius="xl"
          disabled={disabled}
          rightSection={<ChevronDown size={14} aria-hidden />}
          data-testid={testId}
        >
          {t("agents.chosenOf", { label, chosen, total })}
        </Button>
      </Menu.Target>
      <Menu.Dropdown>{children}</Menu.Dropdown>
    </Menu>
  );
}

const toggled = (list: string[], item: string) =>
  list.includes(item) ? list.filter((i) => i !== item) : [...list, item];

function DomainsChip({
  domains,
  chosen,
  onChange,
  saves,
  disabled,
  testId,
}: {
  domains: string[];
  chosen: string[];
  onChange: (domains: string[]) => void;
  /** Whether a choice is saved as it is made. */
  saves: boolean;
  disabled: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  return (
    <ListChip
      label={t("agents.domains")}
      chosen={chosen.length}
      total={domains.length}
      disabled={disabled}
      testId={testId}
    >
      <NavBarDomainList
        domains={domains}
        checkedDomains={new Set(chosen)}
        onToggle={(d) => onChange(toggled(chosen, d))}
        saves={saves}
      />
    </ListChip>
  );
}

/** The question generator's own settings, which Provisa names (contract.py, GENERATOR_SETTINGS). */
const SETTING_LABELS: Readonly<Record<string, string>> = {
  strict: "nlPage.strictMode",
  languages: "agents.parameter_languages",
  domains: "agents.domains",
};

/** A setting. The person changes one that is theirs to set; one its owners set, or their role
 *  leaves no choice of, is only shown. */
export function SettingBlock({ block, of, inBox = false }: BlockProps & { inBox?: boolean }) {
  const { t } = useTranslation();
  const setting = of.page.settings.find((s) => s.name === block.parameters.setting) as Setting;
  const [draft, setDraft] = useState({ of: of.page, value: setting.value });
  // Each save, kept or refused, gives the page again: its value replaces the one being set.
  if (draft.of !== of.page) setDraft({ of: of.page, value: setting.value });
  const typed = setting.type === "text" || setting.type === "number" || setting.type === "date";
  const disabled = setting.setter !== "person" || setting.fixed || of.held;
  const label =
    setting.name in SETTING_LABELS ? t(SETTING_LABELS[setting.name]) : readable(setting.name);
  const set = (value: AgentValue) => {
    setDraft({ of: of.page, value });
    if (!typed) of.onSetting(setting.name, value);
  };
  const testId = `agent-value-${setting.name}`;
  if (setting.name === "strict")
    return (
      <HelpBubble
        title={t("nlPage.strictHelpTitle")}
        paragraphs={[t("nlPage.strictModeTooltip")]}
        ariaLabel={label}
        testId="agent-strict-help"
        target={
          <Tip text={setting.fixed && t("nlPage.strictLocked")}>
            <span>
              <Switch
                data-changes="true"
                size="sm"
                label={label}
                checked={draft.value === true}
                disabled={disabled}
                onChange={(e) => set(e.currentTarget.checked)}
                data-testid={testId}
              />
            </span>
          </Tip>
        }
      />
    );
  if (inBox && (setting.type === "domains" || setting.type === "choices")) {
    const chosen = (draft.value ?? []) as string[];
    if (setting.type === "domains")
      return (
        <DomainsChip
          domains={setting.options}
          chosen={chosen}
          onChange={set}
          saves
          disabled={disabled}
          testId={testId}
        />
      );
    return (
      <ListChip
        label={label}
        chosen={chosen.length}
        total={setting.options.length}
        disabled={disabled}
        testId={testId}
      >
        <Stack gap={4} p="sm">
          {setting.options.map((o) => (
            <Checkbox
              data-changes="true"
              key={o}
              label={setting.name === "languages" ? LANGUAGE_NAMES[o] : o}
              checked={chosen.includes(o)}
              onChange={() => set(toggled(chosen, o))}
              data-testid={`${testId}-${o}`}
            />
          ))}
        </Stack>
      </ListChip>
    );
  }
  return (
    <TypedValueInput
      {...setting}
      label={label}
      value={draft.value}
      saves
      disabled={disabled}
      onChange={set}
      onDone={() => {
        if (draft.value !== setting.value) of.onSetting(setting.name, draft.value);
      }}
    />
  );
}

export function DomainsBlock({ of, inBox = false }: BlockProps & { inBox?: boolean }) {
  const { t } = useTranslation();
  const chosen = of.domains ?? of.offer.domains;
  if (inBox)
    return (
      <DomainsChip
        domains={of.offer.domains}
        chosen={chosen}
        onChange={of.onDomains}
        saves={false}
        disabled={of.held}
        testId="agent-domains"
      />
    );
  return (
    <MultiSelect
      label={t("agents.domains")}
      options={of.offer.domains.map((d) => ({ id: d, label: d }))}
      value={chosen}
      onChange={of.onDomains}
    />
  );
}

export function RoleBlock() {
  return <RoleSelector radius="xl" testId="agent-role" />;
}

const IN_BOX: Record<string, (props: BlockProps & { inBox: boolean }) => ReactNode> = {
  domains: DomainsBlock,
  role: RoleBlock,
  setting: SettingBlock,
};

/** Whether `block` is drawn in the question box of `layout`, not in a row of its own. */
// eslint-disable-next-line react-refresh/only-export-components -- beside what draws it
export const drawnInBox = (block: AgentBlock, layout: AgentBlock[]): boolean =>
  block.parameters.in_box === true && layout.some((b) => b.widget === "question_box");

/** The question and what it takes with it. Once a conversation has started its box is the one place
 *  to type (REQ-2465), and this keeps the values and choices alone. */
export function QuestionBox({ block, of, inBox }: BlockProps & { inBox: AgentBlock[] }) {
  const { t } = useTranslation();
  const { question, values } = of.typed;
  const missing = of.ask.some((v) => v.required && !given(values[v.name]));
  const mayAsk = !of.held && question.trim() !== "" && !missing;
  const ask = () => {
    if (!mayAsk) return;
    of.onAsk(questionWith(question, of.ask, values));
    of.onTyped({ question: "", values });
  };
  return (
    <Paper withBorder radius="lg" className="nl-ask" data-testid="agent-question-box">
      {!of.started && (
        <Textarea
          variant="unstyled"
          size="md"
          aria-label={t("agents.question")}
          placeholder={String(block.parameters.placeholder) || t("agents.questionPlaceholder")}
          value={question}
          autosize
          minRows={2}
          maxRows={8}
          onChange={(e) => of.onTyped({ question: e.currentTarget.value, values })}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              ask();
            }
          }}
          data-testid="agent-question"
        />
      )}
      {of.ask.length > 0 && (
        <Group gap="sm" align="flex-end" mb="xs">
          {of.ask.map((v) => (
            <TypedValueInput
              key={v.name}
              {...v}
              value={values[v.name]}
              onChange={(value) => of.onTyped({ question, values: { ...values, [v.name]: value } })}
              saves={false}
            />
          ))}
        </Group>
      )}
      <Group gap="xs">
        {inBox.map((b, i) => {
          const Draw = IN_BOX[b.widget];
          return <Draw key={i} block={b} of={of} inBox />;
        })}
        {!of.started && (
          <Group gap="xs" wrap="nowrap" className="nl-ask__send">
            <Text size="xs" c="dimmed">
              {t("nlPage.sendHint", { keys: shortcutLabel("run") })}
            </Text>
            <ShortcutActionIcon
              shortcut="run"
              label={t("agents.ask")}
              size="xl"
              radius="xl"
              variant="filled"
              disabled={!mayAsk}
              onClick={ask}
              data-changes="true" // the agent acts on the question at once
              data-testid="agent-ask"
            >
              <ArrowUp size={20} aria-hidden />
            </ShortcutActionIcon>
          </Group>
        )}
      </Group>
    </Paper>
  );
}
