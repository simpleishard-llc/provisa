// Copyright (c) 2026 Kenneth Stott
// Canary: f38a8d39-6a83-49c6-be91-f127a3a1d601
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996, REQ-2451: a Logs source's one log, read from files: an application's or a web server's,
// or that of a database that is not registered. The log of a registered source is switched on from
// that source; the form says so, and links there.

import { Anchor, Text, TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Select } from "../../components/Select";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import { detailHref } from "../../components/list/useDetailParam";
import { useSources } from "../../hooks/useAdminQueries";
import { LogFields } from "./LogFields";
import { useLogCatalog } from "./useLogCatalog";
import { holdsLog } from "./heldLog";
import type { LogFieldsOf } from "./logs";

interface Props {
  fields: LogFieldsOf;
  setFields: (fields: LogFieldsOf) => void;
  onOpenHolder: (sourceId: string) => void;
}

export function LogsFields({ fields, setFields, onOpenHolder }: Props) {
  const { t } = useTranslation();
  const catalog = useLogCatalog();
  const { sources } = useSources();
  const holders = sources.filter((s) => holdsLog(s.type) && !s.isSystem);
  const id = (control: string) => `logs-${control}`;
  // Another kind of log is in other formats: what the last one was read by is cleared.
  const choosePreset = (name: string) =>
    setFields({
      ...fields,
      logs_preset: name,
      logs_format: "",
      logs_line_prefix: "",
      ...(!name && { logs_describes: "" }),
    });
  return (
    <>
      <Text size="sm" c="dimmed" style={{ flexBasis: "100%" }} data-testid={id("held-note")}>
        {t("logsFields.heldNote")}{" "}
        {holders.length === 0 ? (
          <Anchor component={Link} to="/sources" size="sm">
            {t("logsFields.heldLink")}
          </Anchor>
        ) : (
          holders.map((s, at) => (
            <span key={s.id}>
              {at > 0 && ", "}
              <Anchor
                component={Link}
                to={detailHref("sources", s.id, "settings")}
                size="sm"
                onClick={(e) => {
                  if (e.metaKey || e.ctrlKey || e.shiftKey) return; // to a tab of its own
                  e.preventDefault();
                  onOpenHolder(s.id);
                }}
              >
                {s.id}
              </Anchor>
            </span>
          ))
        )}
      </Text>
      <FieldGroup>
        <FormField size="medium" docs="sources/#logs" help={t("logsFields.presetHelp")}>
          <Select
            label={t("logsFields.preset")}
            data={[
              { value: "", label: t("logsFields.presets.none") },
              ...catalog.presets
                .filter((p) => p.files)
                .map((p) => ({ value: p.name, label: t(`logsFields.presets.${p.name}`) })),
            ]}
            value={fields.logs_preset ?? ""}
            onChange={(v) => choosePreset(v ?? "")}
            allowDeselect={false}
            data-testid={id("preset")}
          />
        </FormField>
        {fields.logs_preset && (
          <FormField size="medium" docs="sources/#logs" help={t("logsFields.describesHelp")}>
            <TextInput
              required
              label={t("logsFields.describes")}
              value={fields.logs_describes ?? ""}
              onChange={(e) => setFields({ ...fields, logs_describes: e.currentTarget.value })}
              placeholder="billing"
              data-testid={id("describes")}
            />
          </FormField>
        )}
      </FieldGroup>
      <LogFields log={fields} setLog={setFields} id={id} {...catalog} />
    </>
  );
}
