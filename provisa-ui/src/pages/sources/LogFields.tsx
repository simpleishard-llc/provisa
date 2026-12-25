// Copyright (c) 2026 Kenneth Stott
// Canary: a7f0c0f2-3d5b-4d0e-9a53-0b1d2f6f2451
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996, REQ-2451: a log's files and the format their records are in, and what they hold before
// the log is saved: the files the glob matches, the columns, and the first rows as they would
// land. In a Logs source's form, and in the form of a source whose server writes its log to files.

import { useState, type ReactNode } from "react";
import { Alert, Button, ScrollArea, Table, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { Eye } from "lucide-react";
import { useTranslation } from "react-i18next";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import {
  LOGS_OWN_COLUMNS,
  LOGS_REGEX,
  logsMapping,
  logsMissing,
  previewLogs,
  type LogFieldsOf,
  type LogsPreview,
} from "./logs";
import type { LogCatalog } from "./useLogCatalog";

const STDERR = "postgresql_stderr";
const mono = { input: { fontFamily: "var(--mantine-font-family-monospace)" } };

interface Props extends LogCatalog {
  log: LogFieldsOf;
  setLog: (log: LogFieldsOf) => void;
  /** What the test ids of its controls begin with. */
  id: (control: string) => string;
  /** Whether the line prefix of a database's plain log is asked for. */
  linePrefix?: boolean;
  /** What is said of the format chosen, below it. */
  formatNote?: ReactNode;
}

/** Whether a database's log is in its plain format, as the server tells it (provisa/logs): by the
 *  format chosen, else by a line prefix, which only that one has, else by the files' name. */
function isPlain(log: LogFieldsOf): boolean {
  if (log.logs_format) return log.logs_format === STDERR;
  if (log.logs_line_prefix) return true;
  const name = (log.logs_glob ?? "").split("/").pop()!;
  return !name.includes(".csv") && !name.includes(".json");
}

function shown(value: unknown): string {
  if (value === null || value === undefined) return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** A short value on one line; a long one (a message, a stack trace) as written. */
function cellStyle(text: string) {
  const long = text.length > 40 || text.includes("\n");
  return { maxWidth: 360, whiteSpace: long ? ("pre-wrap" as const) : ("nowrap" as const) };
}

export function LogFields({
  log,
  setLog,
  id,
  linePrefix = true,
  formatNote,
  formats,
  presets,
  formatsError,
}: Props) {
  const { t } = useTranslation();
  // What was read, for the settings it was read with: shown while the log still has them.
  const [answer, setAnswer] = useState<{
    of: string;
    preview?: LogsPreview;
    error?: string;
  } | null>(null);
  const [reading, setReading] = useState(false);
  const preset = presets.find((p) => p.name === log.logs_preset);
  const asked = JSON.stringify(logsMapping(log));
  const preview = answer?.of === asked ? answer.preview : undefined;
  const previewError = answer?.of === asked ? answer.error : undefined;
  const set = (key: string, value: string) => setLog({ ...log, [key]: value });

  // The formats in their groups, as the server lists them; each named in the reader's language.
  const groups: { group: string; items: { value: string; label: string }[] }[] = [];
  for (const format of formats ?? []) {
    if (preset && !preset.formats.includes(format.name)) continue;
    const label = t(`logsFields.group.${format.group}`);
    let group = groups.find((g) => g.group === label);
    if (!group) {
      group = { group: label, items: [] };
      groups.push(group);
    }
    group.items.push({ value: format.name, label: t(`logsFields.formats.${format.name}`) });
  }

  const read = async () => {
    setReading(true);
    try {
      setAnswer({ of: asked, preview: await previewLogs(logsMapping(log)) });
    } catch (failed) {
      setAnswer({ of: asked, error: (failed as Error).message });
    } finally {
      setReading(false);
    }
  };

  const columns = (preview?.columns ?? []).filter((c) => !LOGS_OWN_COLUMNS.has(c.name));
  const prefixed = linePrefix && preset?.formats.includes(STDERR) && isPlain(log);
  // Only the plain format has a line prefix: the server refuses one beside another.
  const chooseFormat = (name: string) =>
    setLog({
      ...log,
      logs_format: name,
      ...(name && name !== STDERR && log.logs_line_prefix && { logs_line_prefix: "" }),
    });
  const text = (key: string, label: string, required = false) => ({
    required,
    label,
    value: log[key] ?? "",
    onChange: (e: { currentTarget: { value: string } }) => set(key, e.currentTarget.value),
  });
  return (
    <>
      <FieldGroup>
        <FormField size="long" docs="sources/#logs" help={t("logsFields.globHelp")}>
          <TextInput
            {...text("logs_glob", t("logsFields.glob"), true)}
            placeholder={preset ? "/var/log/postgresql/*.csv" : "/var/log/system.log*"}
            data-testid={id("glob")}
          />
        </FormField>
        <FormField size="medium" docs="sources/#logs" help={t("logsFields.formatHelp")}>
          <Select
            required={!preset}
            label={t("logsFields.format")}
            placeholder={
              formats === null && !formatsError
                ? t("logsFields.loadingFormats")
                : preset
                  ? t("logsFields.formatByName")
                  : undefined
            }
            data={groups}
            value={log.logs_format || null}
            onChange={(v) => chooseFormat(v ?? "")}
            searchable
            clearable={Boolean(preset)}
            allowDeselect={false}
            error={formatsError ?? undefined}
            data-testid={id("format")}
          />
        </FormField>
        {prefixed && (
          <FormField size="medium" docs="sources/#logs" help={t("logsFields.linePrefixHelp")}>
            <TextInput
              {...text("logs_line_prefix", t("logsFields.linePrefix"))}
              placeholder="%m [%p] "
              styles={mono}
              data-testid={id("line-prefix")}
            />
          </FormField>
        )}
      </FieldGroup>
      {formatNote}
      {log.logs_format === LOGS_REGEX && (
        <FieldGroup>
          <FormField size="long" hint={t("logsFields.patternHint")}>
            <TextInput
              {...text("logs_pattern", t("logsFields.pattern"), true)}
              placeholder="(?P<level>[A-Z]+) (?P<message>.*)"
              styles={mono}
              data-testid={id("pattern")}
            />
          </FormField>
          <FormField size="long" docs="sources/#logs" help={t("logsFields.recordStartHelp")}>
            <TextInput
              {...text("logs_record_start", t("logsFields.recordStart"))}
              placeholder="\d{4}-\d{2}-\d{2} "
              styles={mono}
              data-testid={id("record-start")}
            />
          </FormField>
        </FieldGroup>
      )}
      <FieldGroup>
        <Button
          variant="light"
          leftSection={<Eye size={14} />}
          loading={reading}
          disabled={logsMissing(log).length > 0}
          onClick={read}
          data-testid={id("preview")}
        >
          {t("logsFields.preview")}
        </Button>
      </FieldGroup>
      {previewError && (
        <Alert color="red" data-testid={id("preview-error")}>
          {previewError}
        </Alert>
      )}
      {preview && (
        <div data-testid={id("preview-result")} style={{ minWidth: 0, maxWidth: "100%" }}>
          <Text size="sm" fw={500}>
            {t("logsFields.filesFound", { count: preview.files.length })}
          </Text>
          {preview.files.map((file) => (
            <Text key={file.path} size="sm" ff="monospace">
              {file.path}
            </Text>
          ))}
          <Text size="sm" fw={500} mt="sm">
            {t("logsFields.columns")}
          </Text>
          <Text size="sm" ff="monospace">
            {columns.map((c) => `${c.name} ${c.type}`).join(", ")}
          </Text>
          <Text size="sm" fw={500} mt="sm">
            {t("logsFields.firstRows", { count: preview.rows.length })}
          </Text>
          <ScrollArea type="auto" style={{ maxWidth: "100%" }}>
            <Table striped withTableBorder fz="xs" data-testid={id("preview-rows")}>
              <Table.Thead>
                <Table.Tr>
                  {columns.map((c) => (
                    <Table.Th key={c.name}>{c.name}</Table.Th>
                  ))}
                  <Table.Th>{t("logsFields.parseError")}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {preview.rows.map((row, at) => (
                  <Table.Tr key={at}>
                    {columns.map((c) => (
                      <Table.Td key={c.name} style={cellStyle(shown(row[c.name]))}>
                        {shown(row[c.name])}
                      </Table.Td>
                    ))}
                    <Table.Td style={{ maxWidth: 360 }}>{shown(row._parse_error)}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </ScrollArea>
        </div>
      )}
    </>
  );
}
