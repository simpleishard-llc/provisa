// Copyright (c) 2026 Kenneth Stott
// Canary: f38a8d39-6a83-49c6-be91-f127a3a1d601
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996, REQ-2451: a Logs source's one log, read from files: the log of an application, a web
// server or a system, which is of no registered source. The log of a database is a setting of that
// database's source: the form says so, and links to the sources that can read their own. A log kept
// with a preset (from a configuration file, for a database nobody registered) shows what it is.

import { Alert, Anchor, Text } from "@mantine/core";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { FormField, ReadRow } from "../../components/form/FormLayout";
import { detailHref } from "../../components/list/useDetailParam";
import { useSources } from "../../hooks/useAdminQueries";
import { LogFields } from "./LogFields";
import { useLogCatalog } from "./useLogCatalog";
import { holdsLog, typeHoldingFormat, type OfHeldLog } from "./heldLog";
import { SOURCE_TYPES } from "./constants";
import type { LogFieldsOf } from "./logs";

interface Props extends OfHeldLog {
  fields: LogFieldsOf;
  setFields: (fields: LogFieldsOf) => void;
}

/** A link to this page, which reads its address when it opens: a click opens what it names here,
 *  and one with a modifier key opens the address in a tab of its own. */
function HereLink({ to, open, children }: { to: string; open: () => void; children: ReactNode }) {
  return (
    <Anchor
      component={Link}
      to={to}
      inherit
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault();
        open();
      }}
    >
      {children}
    </Anchor>
  );
}

export function LogsFields({ fields, setFields, onOpenHolder, onNewSource }: Props) {
  const { t } = useTranslation();
  const catalog = useLogCatalog();
  const { sources } = useSources();
  const holders = sources.filter((s) => holdsLog(s.type) && !s.isSystem);
  const id = (control: string) => `logs-${control}`;
  const linksTo = (some: typeof holders) =>
    some.map((s, at) => (
      <span key={s.id}>
        {at > 0 && ", "}
        <HereLink to={detailHref("sources", s.id, "settings")} open={() => onOpenHolder(s.id)}>
          {s.id}
        </HereLink>
      </span>
    ));
  // The type of database whose own log is in the format chosen.
  const database = fields.logs_preset ? undefined : typeHoldingFormat(fields.logs_format);
  const ofDatabase = holders.filter((s) => s.type === database);
  return (
    <>
      <Text size="sm" c="dimmed" style={{ flexBasis: "100%" }} data-testid={id("held-note")}>
        {t("logsFields.heldNote")}
        {holders.length > 0 && <> {linksTo(holders)}</>}
      </Text>
      {fields.logs_preset && (
        <ReadRow
          label={t("logsFields.preset")}
          value={t(`logsFields.presets.${fields.logs_preset}`)}
          testId={id("kept")}
        />
      )}
      {fields.logs_describes && (
        <ReadRow
          label={t("logsFields.describes")}
          value={fields.logs_describes}
          hint={t("logsFields.describesHelp")}
          size="long"
          testId={id("kept-describes")}
        />
      )}
      {fields.logs_line_prefix && (
        <ReadRow
          label={t("logsFields.linePrefix")}
          value={fields.logs_line_prefix}
          testId={id("kept-line-prefix")}
        />
      )}
      <LogFields
        log={fields}
        setLog={setFields}
        id={id}
        linePrefix={false}
        formatNote={
          database && (
            <FormField size="full">
              <Alert color="blue" variant="light" data-testid={id("database-note")}>
                {t("logsFields.databaseNote")} {linksTo(ofDatabase)}
                {ofDatabase.length > 0 && ", "}
                <HereLink to={`/sources?new=${database}`} open={() => onNewSource(database)}>
                  {t("logsFields.newDatabaseSource", {
                    type: SOURCE_TYPES.find((offer) => offer.value === database)?.label,
                  })}
                </HereLink>
              </Alert>
            </FormField>
          )
        }
        {...catalog}
      />
    </>
  );
}
