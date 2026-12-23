// Copyright (c) 2026 Kenneth Stott
// Canary: a7f0c0f2-3d5b-4d0e-9a53-0b1d2f6f2451
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996, REQ-2451: one log of a Logs source -- the files it reads and the format their records
// are in, or, for a log a registered source keeps, that source and, if it has one, the login the
// log is read with -- and what it holds before it is saved: the files the glob matches, the
// columns, and the first rows as they would land.

import { useState } from "react";
import { Alert, Button, Checkbox, ScrollArea, Table, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { Eye } from "lucide-react";
import { useTranslation } from "react-i18next";
import { FieldGroup, FormChecks, FormField } from "../../components/form/FormLayout";
import { useSources } from "../../hooks/useAdminQueries";
import {
  LOGS_OWN_COLUMNS,
  LOGS_REGEX,
  hasOwnLogin,
  logMapping,
  logMissing,
  previewLogs,
  type LogFieldsOf,
  type LogFormat,
  type LogPreset,
  type LogsPreview,
} from "./logs";

const STDERR = "postgresql_stderr";
const mono = { input: { fontFamily: "var(--mantine-font-family-monospace)" } };

interface Props {
  log: LogFieldsOf;
  setLog: (log: LogFieldsOf) => void;
  /** Whether the log is one of a list, and so has a name of its own. */
  named: boolean;
  /** What the test ids of its controls begin with. */
  id: (control: string) => string;
  formats: LogFormat[] | null;
  presets: LogPreset[];
  formatsError: string | null;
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

/** One of the sources there are; of ``type`` alone, where one is given. */
function SourceField({
  type,
  help,
  ...props
}: {
  type?: string;
  help: string;
  label: string;
  value: string | null;
  onChange: (id: string | null) => void;
  "data-testid": string;
}) {
  const { sources } = useSources();
  const offered = sources.filter((s) => !type || s.type === type).map((s) => s.id);
  return (
    <FormField size="medium" docs="sources/#logs" help={help}>
      <Select required searchable allowDeselect={false} data={offered} {...props} />
    </FormField>
  );
}

export function LogFields({ log, setLog, named, id, formats, presets, formatsError }: Props) {
  const { t } = useTranslation();
  // What was read, for the settings it was read with: shown while the log still has them.
  const [answer, setAnswer] = useState<{
    of: string;
    preview?: LogsPreview;
    error?: string;
  } | null>(null);
  const [reading, setReading] = useState(false);
  const preset = presets.find((p) => p.name === log.logs_preset);
  const viaSource = preset ? preset.source_type !== null : Boolean(log.logs_via);
  const asked = JSON.stringify(logMapping(log));
  const preview = answer?.of === asked ? answer.preview : undefined;
  const previewError = answer?.of === asked ? answer.error : undefined;
  const change = (patch: LogFieldsOf) => setLog({ ...log, ...patch });
  const set = (key: string, value: string) => change({ [key]: value });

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

  // Another kind of log is read from another place: what the last one was read by is cleared.
  const choosePreset = (name: string) => {
    const source = presets.find((p) => p.name === name)?.source_type;
    change({
      logs_preset: name,
      logs_format: "",
      logs_line_prefix: "",
      logs_via: "",
      logs_own_login: "",
      ...(source && { logs_glob: "" }),
      ...(!name && { logs_describes: "" }),
    });
  };

  const read = async () => {
    setReading(true);
    try {
      setAnswer({ of: asked, preview: await previewLogs(logMapping(log)) });
    } catch (failed) {
      setAnswer({ of: asked, error: (failed as Error).message });
    } finally {
      setReading(false);
    }
  };

  const columns = (preview?.columns ?? []).filter((c) => !LOGS_OWN_COLUMNS.has(c.name));
  const prefixed = preset
    ? preset.formats.includes(STDERR) && (!log.logs_format || log.logs_format === STDERR)
    : log.logs_format === STDERR;
  const text = (key: string, label: string, required = false) => ({
    required,
    label,
    value: log[key] ?? "",
    onChange: (e: { currentTarget: { value: string } }) => set(key, e.currentTarget.value),
  });
  return (
    <>
      <FieldGroup>
        {named && (
          <FormField size="medium" hint={t("logsFields.nameHint")}>
            <TextInput
              {...text("logs_name", t("logsFields.name"), true)}
              data-testid={id("name")}
            />
          </FormField>
        )}
        <FormField size="medium" docs="sources/#logs" help={t("logsFields.presetHelp")}>
          <Select
            label={t("logsFields.preset")}
            data={[
              { value: "", label: t("logsFields.presets.none") },
              ...presets.map((p) => ({ value: p.name, label: t(`logsFields.presets.${p.name}`) })),
            ]}
            value={log.logs_preset ?? ""}
            onChange={(v) => choosePreset(v ?? "")}
            allowDeselect={false}
            data-testid={id("preset")}
          />
        </FormField>
        {viaSource ? (
          <SourceField
            help={t("logsFields.viaHelp")}
            type={preset?.source_type ?? undefined}
            label={t("logsFields.via")}
            value={log.logs_via || null}
            // A warehouse's own history is most often of itself: said, and still to be changed.
            onChange={(v) =>
              change({ logs_via: v ?? "", logs_describes: log.logs_describes || (v ?? "") })
            }
            data-testid={id("via")}
          />
        ) : (
          <>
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
                onChange={(v) => set("logs_format", v ?? "")}
                searchable
                clearable={Boolean(preset)}
                allowDeselect={false}
                error={formatsError ?? undefined}
                data-testid={id("format")}
              />
            </FormField>
          </>
        )}
        {preset && (
          <SourceField
            help={t("logsFields.describesHelp")}
            label={t("logsFields.describes")}
            value={log.logs_describes || null}
            onChange={(v) => set("logs_describes", v ?? "")}
            data-testid={id("describes")}
          />
        )}
        {!viaSource && prefixed && (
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
      {viaSource && (
        <FormChecks>
          <FormField size="long" docs="sources/#logs" help={t("logsFields.ownLoginHint")}>
            <Checkbox
              label={t("logsFields.ownLogin")}
              checked={hasOwnLogin(log)}
              onChange={(e) => set("logs_own_login", e.currentTarget.checked ? "true" : "")}
              data-testid={id("own-login")}
            />
          </FormField>
        </FormChecks>
      )}
      {viaSource && hasOwnLogin(log) && (
        <FieldGroup>
          <FormField size="medium">
            <TextInput
              {...text("logs_username", t("logsFields.username"), true)}
              data-testid={id("username")}
            />
          </FormField>
          <FormField size="medium" hint={t("logsFields.passwordHint")}>
            <TextInput
              {...text("logs_password", t("logsFields.password"), true)}
              placeholder="${secret:NAME}"
              styles={mono}
              data-testid={id("password")}
            />
          </FormField>
          {(preset?.credential ?? []).map((key) => (
            <FormField key={key} size="medium">
              <TextInput {...text(`logs_${key}`, t(`logsFields.${key}`))} data-testid={id(key)} />
            </FormField>
          ))}
        </FieldGroup>
      )}
      <FieldGroup>
        <Button
          variant="light"
          leftSection={<Eye size={14} />}
          loading={reading}
          disabled={logMissing(log, viaSource).length > 0}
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
          {!viaSource && (
            <Text size="sm" fw={500}>
              {t("logsFields.filesFound", { count: preview.files.length })}
            </Text>
          )}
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
                  {!viaSource && <Table.Th>{t("logsFields.parseError")}</Table.Th>}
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
                    {!viaSource && (
                      <Table.Td style={{ maxWidth: 360 }}>{shown(row._parse_error)}</Table.Td>
                    )}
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
