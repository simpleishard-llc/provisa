// Copyright (c) 2026 Kenneth Stott
// Canary: 0b6f2d95-7ce1-4a38-b5f4-91d0a8e3c762
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: a registered source's own log, in that source's form -- the switch, how the log
// stands, and what it is read with: the files its server writes it to, or, for one the source
// keeps, a login of the log's own where it has one -- and, where a Logs source has been reading
// this database's log, the offer to attach it.

import { useEffect, useState } from "react";
import { Alert, Button, Checkbox, Switch, Text, TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { FieldGroup, FormChecks, FormField } from "../../components/form/FormLayout";
import { useAttachLog } from "../../hooks/useAdminQueries";
import { LogFields } from "./LogFields";
import { useLogCatalog } from "./useLogCatalog";
import {
  fetchHeldLogs,
  hasOwnLogin,
  heldInFiles,
  heldLogOn,
  heldLoginKeys,
  type HeldLogOffer,
  type HeldLogStatus,
} from "./heldLog";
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
  /** Called once a log was attached: the source as it stands is read again. */
  onAttached: () => void;
}

export function HeldLogFields({ type, sourceId, log, setLog, onAttached }: Props) {
  const { t, i18n } = useTranslation();
  const on = heldLogOn(log);
  const files = heldInFiles(type);
  const catalog = useLogCatalog();
  const { attachLog, loading: attaching } = useAttachLog();
  const [held, setHeld] = useState<{
    of: string;
    status?: HeldLogStatus;
    offer?: HeldLogOffer;
    error?: string;
  } | null>(null);
  const [attached, setAttached] = useState(0); // read again once a log is this source's
  const [attachError, setAttachError] = useState<string | null>(null);
  useEffect(() => {
    if (sourceId === null) return;
    let live = true;
    fetchHeldLogs(sourceId).then(
      (found) => live && setHeld({ of: sourceId, status: found.logs[0], offer: found.offers[0] }),
      (failed: Error) => live && setHeld({ of: sourceId, error: failed.message }),
    );
    return () => {
      live = false;
    };
  }, [sourceId, attached]);
  const here = held !== null && held.of === sourceId ? held : null;
  const status = here?.status;
  const offer = here?.offer;
  const set = (key: string, value: string) => setLog({ ...log, [key]: value });
  const text = (key: string, required = false) => ({
    required,
    label: t(`logsFields.${key}`),
    value: log[`logs_${key}`] ?? "",
    onChange: (e: { currentTarget: { value: string } }) =>
      set(`logs_${key}`, e.currentTarget.value),
    "data-testid": `held-log-${key}`,
  });
  const attach = async () => {
    if (!sourceId || !offer) return;
    setAttachError(null);
    const said = await attachLog(sourceId, offer.logs_source);
    if (!said.success) {
      setAttachError(said.message);
      return;
    }
    setAttached((n) => n + 1);
    onAttached();
  };
  return (
    <>
      {offer && (
        <Alert color="blue" style={FULL} data-testid="held-log-offer">
          <Text size="sm">{t("logsFields.offer", { source: offer.logs_source })}</Text>
          <Button
            size="xs"
            mt="xs"
            onClick={attach}
            loading={attaching}
            data-testid="held-log-attach"
          >
            {t("logsFields.attach")}
          </Button>
          {attachError && (
            <Text size="sm" c="red" mt="xs">
              {attachError}
            </Text>
          )}
        </Alert>
      )}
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
      {status && (
        <Text size="sm" c="dimmed" style={FULL} data-testid="held-log-status">
          {status.read_at === null
            ? t("logsFields.neverRead", { table: status.table })
            : t("logsFields.lastRead", {
                table: status.table,
                at: new Date(status.read_at).toLocaleString(i18n.language),
                rows: (status.rows ?? 0).toLocaleString(i18n.language),
              })}
        </Text>
      )}
      {(status?.error || here?.error) && (
        <Alert color="red" style={FULL} data-testid="held-log-error">
          {status?.error ?? here?.error}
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
