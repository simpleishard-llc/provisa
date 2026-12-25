// Copyright (c) 2026 Kenneth Stott
// Canary: 0d7c3e85-6a19-4b2f-9e41-7b5a2c8d1f63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A command's command bindings: its name in each language. A language left alone offers the
// command under its own name; a binding renames it there or leaves it out. SQL is always offered,
// since every language compiles to it. The MCP binding may name a template, one HTML file the
// result is shown in, with the output columns it needs (REQ-2466).

import { Button, Checkbox, FileButton, Group, Table, Tabs, Text, TextInput } from "@mantine/core";
import { DetailTabList } from "../../components/detail/DetailTabList";
import { FormField, FormLayout } from "../../components/form/FormLayout";
import { TagsInput } from "../../components/Select";
import { useTranslation } from "react-i18next";
import type { LanguageBinding, ResultTemplate } from "../../api/actions";
import {
  BINDING_LANGUAGES,
  COMMAND_SECTIONS,
  type BindingLanguage,
  type CommandSection,
  type LanguageBindings,
} from "./bindingLanguages";

/** The command's sections, one tab each, the same in its read view and its form. */
export function CommandSectionTabs({
  value,
  onChange,
}: {
  value: CommandSection;
  onChange: (section: CommandSection) => void;
}) {
  const { t } = useTranslation();
  return (
    <Tabs value={value} onChange={(v) => v && onChange(v as CommandSection)} mb="sm">
      <DetailTabList aria-label={t("commandBindings.sectionsLabel")}>
        {COMMAND_SECTIONS.map((section) => (
          <Tabs.Tab key={section} value={section} data-testid={`command-section-${section}`}>
            {t(`commandBindings.section_${section}`)}
          </Tabs.Tab>
        ))}
      </DetailTabList>
    </Tabs>
  );
}

/** Each language's command binding, as the read view shows it. */
export function CommandBindingsRead({
  name,
  bindings,
}: {
  name: string;
  bindings: LanguageBindings;
}) {
  const { t } = useTranslation();
  return (
    <>
      <Table data-testid="command-bindings-read">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("commandBindings.language")}</Table.Th>
            <Table.Th>{t("commandBindings.name")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {BINDING_LANGUAGES.map((language) => {
            const binding = bindings[language];
            return (
              <Table.Tr key={language} data-testid={`command-binding-read-${language}`}>
                <Table.Td>{t(`commandBindings.lang_${language}`)}</Table.Td>
                <Table.Td>
                  {binding?.exclude ? (
                    <Text size="sm" c="dimmed">
                      {t("commandBindings.notOffered")}
                    </Text>
                  ) : (
                    <Text size="sm" ff="monospace">
                      {binding?.name || name}
                    </Text>
                  )}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      <TemplateRead template={bindings.mcp?.template} />
    </>
  );
}

/** The template the command's result is shown in, as the read view shows it; nothing without one. */
function TemplateRead({ template }: { template: ResultTemplate | undefined }) {
  const { t } = useTranslation();
  if (template === undefined) return null;
  return (
    <div data-testid="command-template-read">
      <Text size="sm" fw={500} mt="sm">
        {t("commandBindings.template")}
      </Text>
      <Text size="sm" ff="monospace">
        {template.name}
      </Text>
      <Text size="sm" c="dimmed">
        {t("commandBindings.templateNeeds", { columns: template.columns.join(", ") })}
      </Text>
    </div>
  );
}

/** The template on the MCP binding, as the form edits it: the file, chosen, and the output columns
 *  it needs, any of those the command returns offered. */
function TemplateFields({
  template,
  returned,
  onChange,
}: {
  template: ResultTemplate | undefined;
  returned: string[];
  onChange: (template: ResultTemplate | undefined) => void;
}) {
  const { t } = useTranslation();
  const choose = async (file: File | null) => {
    if (file === null) return;
    onChange({ name: file.name, html: await file.text(), columns: template?.columns ?? [] });
  };
  return (
    <FormLayout>
      <FormField size="full">
        <Text size="sm" fw={500} mt="sm">
          {t("commandBindings.template")}
        </Text>
        <Text size="sm" c="dimmed" mb="xs">
          {t("commandBindings.templateHint")}
        </Text>
        <Group gap="xs">
          {template !== undefined && (
            <Text size="sm" ff="monospace" data-testid="command-template-name">
              {template.name}
            </Text>
          )}
          <FileButton onChange={(file) => void choose(file)} accept=".html,.htm,text/html">
            {(props) => (
              <Button {...props} size="xs" variant="light" data-testid="command-template-choose">
                {t("commandBindings.templateChoose")}
              </Button>
            )}
          </FileButton>
          {template !== undefined && (
            <Button
              size="xs"
              variant="subtle"
              onClick={() => onChange(undefined)}
              data-testid="command-template-remove"
            >
              {t("commandBindings.templateRemove")}
            </Button>
          )}
        </Group>
      </FormField>
      {template !== undefined && (
        <FormField size="long">
          <TagsInput
            label={t("commandBindings.templateColumns")}
            data={returned}
            value={template.columns}
            onChange={(columns) => onChange({ ...template, columns })}
            data-testid="command-template-columns"
          />
        </FormField>
      )}
    </FormLayout>
  );
}

/** Each language's command binding, as the form edits it. */
export function CommandBindingsFields({
  name,
  bindings,
  returned,
  onChange,
}: {
  name: string;
  bindings: LanguageBindings;
  /** The columns the command returns, where the form knows them. */
  returned: string[];
  onChange: (bindings: LanguageBindings) => void;
}) {
  const { t } = useTranslation();
  const set = (language: BindingLanguage, binding: LanguageBinding) => {
    const next = { ...bindings };
    if (!binding.exclude && !binding.name && !binding.template) delete next[language];
    else next[language] = binding;
    onChange(next);
  };
  return (
    <>
      <Text size="sm" c="dimmed" mb="xs">
        {t("commandBindings.hint")}
      </Text>
      <Table data-testid="command-bindings-fields">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("commandBindings.language")}</Table.Th>
            <Table.Th>{t("commandBindings.name")}</Table.Th>
            <Table.Th>{t("commandBindings.leaveOut")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {BINDING_LANGUAGES.map((language) => {
            const binding = bindings[language] ?? {};
            const label = t(`commandBindings.lang_${language}`);
            return (
              <Table.Tr key={language}>
                <Table.Td>{label}</Table.Td>
                <Table.Td>
                  <TextInput
                    aria-label={t("commandBindings.nameIn", { language: label })}
                    value={binding.name ?? ""}
                    placeholder={name}
                    disabled={!!binding.exclude}
                    onChange={(e) =>
                      set(language, { ...binding, name: e.currentTarget.value || undefined })
                    }
                    data-testid={`command-binding-name-${language}`}
                  />
                </Table.Td>
                <Table.Td>
                  {language === "sql" ? (
                    <Text size="sm" c="dimmed">
                      {t("commandBindings.sqlAlways")}
                    </Text>
                  ) : (
                    <Checkbox
                      aria-label={t("commandBindings.leaveOutOf", { language: label })}
                      checked={!!binding.exclude}
                      onChange={(e) =>
                        set(
                          language,
                          e.currentTarget.checked ? { exclude: true } : { name: binding.name },
                        )
                      }
                      data-testid={`command-binding-exclude-${language}`}
                    />
                  )}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      {!bindings.mcp?.exclude && (
        <TemplateFields
          template={bindings.mcp?.template}
          returned={returned}
          onChange={(template) => set("mcp", { ...bindings.mcp, template })}
        />
      )}
    </>
  );
}
