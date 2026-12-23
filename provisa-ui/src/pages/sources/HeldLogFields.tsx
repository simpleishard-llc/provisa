// Copyright (c) 2026 Kenneth Stott
// Canary: 0b6f2d95-7ce1-4a38-b5f4-91d0a8e3c762
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: a registered source's own log, in that source's form -- the switch, how the log
// stands, and what it is read with: the files its server writes it to, or, for one the source
// keeps, a login of the log's own where it has one.

import { Alert, Checkbox, Switch, Text, TextInput } from "@mantine/core";
import { Trans, useTranslation } from "react-i18next";
import { FieldGroup, FormChecks, FormField, ReadRow } from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import { RelativeTime } from "../../components/RelativeTime";
import { LogFields } from "./LogFields";
import { useHeldLogs } from "./useHeldLogs";
import { useLogCatalog } from "./useLogCatalog";
import { hasOwnLogin, heldInFiles, heldLogOn, heldLoginKeys } from "./heldLog";
import type { LogFieldsOf } from "./logs";

/** A line of its own among the fields. */
const FULL = { flexBasis: "100%" };
const LOGIN = ["username", "password"];

interface Props {
  type: string;
  /** The source as it is registered; null for one being created, which has no log yet. */
  sourceId: string | null;
  log: LogFieldsOf;
  setLog: (log: LogFieldsOf) => void;
}

export function HeldLogFields({ type, sourceId, log, setLog }: Props) {
  const { t, i18n } = useTranslation();
  const on = heldLogOn(log);
  const files = heldInFiles(type);
  const catalog = useLogCatalog();
  const read = useFormRead();
  const { status, error } = useHeldLogs(sourceId);
  const set = (key: string, value: string) => setLog({ ...log, [key]: value });
  const text = (key: string, required = false) => ({
    required,
    label: t(`logsFields.${key}`),
    value: log[`logs_${key}`] ?? "",
    onChange: (e: { currentTarget: { value: string } }) =>
      set(`logs_${key}`, e.currentTarget.value),
    "data-testid": `held-log-${key}`,
  });
  const failed = status?.error ?? error;
  const stands =
    status &&
    (status.read_at === null ? (
      t("logsFields.neverRead", { table: status.table })
    ) : (
      <Trans
        i18nKey="logsFields.lastRead"
        values={{
          table: status.table,
          rows: (status.rows ?? 0).toLocaleString(i18n.language),
        }}
        components={{ at: <RelativeTime value={status.read_at} /> }}
      />
    ));
  return (
    <>
      <FormChecks>
        <FormField size="long" docs="sources/#logs" help={t("logsFields.ownLogHelp")}>
          <Switch
            label={t("logsFields.ownLog")}
            checked={on}
            onChange={(e) => set("logs_on", e.currentTarget.checked ? "true" : "")}
            data-testid="held-log-on"
          />
        </FormField>
      </FormChecks>
      {read && (stands || failed) && (
        <ReadRow
          label={t("logsFields.ownLogTable")}
          value={stands}
          hint={failed ?? undefined}
          size="long"
        />
      )}
      {!read && stands && (
        <Text size="sm" c="dimmed" style={FULL} data-testid="held-log-status">
          {stands}
        </Text>
      )}
      {!read && failed && (
        <Alert color="red" style={FULL} data-testid="held-log-error">
          {failed}
        </Alert>
      )}
      {on && files && (
        <LogFields
          // What the log is follows from the source: only where its files are is asked.
          log={{ ...log, logs_preset: type, logs_describes: sourceId ?? type }}
          setLog={({ logs_preset: _preset, logs_describes: _describes, ...changed }) =>
            setLog(changed)
          }
          id={(control) => `held-log-${control}`}
          {...catalog}
        />
      )}
      {on && !files && (
        <FormChecks>
          <FormField size="long" docs="sources/#logs" help={t("logsFields.ownLoginHint")}>
            <Checkbox
              label={t("logsFields.ownLogin")}
              checked={hasOwnLogin(log)}
              onChange={(e) => set("logs_own_login", e.currentTarget.checked ? "true" : "")}
              data-testid="held-log-own-login"
            />
          </FormField>
        </FormChecks>
      )}
      {on && !files && hasOwnLogin(log) && (
        <FieldGroup>
          <FormField size="medium">
            <TextInput {...text("username", true)} />
          </FormField>
          <FormField size="medium" hint={t("logsFields.passwordHint")}>
            <TextInput {...text("password", true)} placeholder="${secret:NAME}" />
          </FormField>
          {heldLoginKeys(type)
            .filter((key) => !LOGIN.includes(key))
            .map((key) => (
              <FormField key={key} size="medium">
                <TextInput {...text(key)} />
              </FormField>
            ))}
        </FieldGroup>
      )}
    </>
  );
}
