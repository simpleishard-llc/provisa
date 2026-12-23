// Copyright (c) 2026 Kenneth Stott
// Canary: f38a8d39-6a83-49c6-be91-f127a3a1d601
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996, REQ-2451: a Logs source's logs. A source of one log shows its fields as they are; a
// second one is added to it, and then each is a panel of its own, named as its table is.

import { useEffect, useState } from "react";
import { Button } from "@mantine/core";
import { Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CreateButton } from "../../components/CreateButton";
import { FieldGroup, FormFold, FormFolds } from "../../components/form/FormLayout";
import { LogFields } from "./LogFields";
import {
  fetchLogFormats,
  listedLogs,
  withListedLogs,
  type LogFieldsOf,
  type LogFormat,
  type LogPreset,
} from "./logs";

interface Props {
  /** The source's id, which the table of a source of one log is named for. */
  sourceId: string;
  fields: LogFieldsOf;
  setFields: (fields: LogFieldsOf) => void;
}

export function LogsFields({ sourceId, fields, setFields }: Props) {
  const { t } = useTranslation();
  const [formats, setFormats] = useState<LogFormat[] | null>(null);
  const [presets, setPresets] = useState<LogPreset[]>([]);
  const [formatsError, setFormatsError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetchLogFormats().then(
      (found) => {
        if (!live) return;
        setFormats(found.formats);
        setPresets(found.presets);
      },
      (failed: Error) => live && setFormatsError(failed.message),
    );
    return () => {
      live = false;
    };
  }, []);

  const logs = listedLogs(fields);
  const offered = { formats, presets, formatsError };
  // The first log keeps the name its table has: the source's.
  const add = () =>
    setFields(withListedLogs([...(logs ?? [{ ...fields, logs_name: sourceId }]), {}]));
  return (
    <>
      {logs === null ? (
        <LogFields
          log={fields}
          setLog={setFields}
          named={false}
          id={(control) => `logs-${control}`}
          {...offered}
        />
      ) : (
        <FormFolds id="logs-list">
          {logs.map((log, at) => (
            <FormFold
              key={at}
              value={`log-${at}`}
              title={log.logs_name || t("logsFields.newLog")}
              defaultOpen
            >
              <LogFields
                log={log}
                setLog={(changed) =>
                  setFields(withListedLogs(logs.map((l, i) => (i === at ? changed : l))))
                }
                named
                id={(control) => `logs-${at}-${control}`}
                {...offered}
              />
              {logs.length > 1 && (
                <FieldGroup>
                  <Button
                    variant="subtle"
                    color="red"
                    leftSection={<Trash2 size={14} />}
                    onClick={() => setFields(withListedLogs(logs.filter((_, i) => i !== at)))}
                    data-testid={`logs-${at}-remove`}
                  >
                    {t("logsFields.removeLog")}
                  </Button>
                </FieldGroup>
              )}
            </FormFold>
          ))}
        </FormFolds>
      )}
      <FieldGroup>
        <CreateButton
          variant="light"
          label={t("logsFields.addLog")}
          onClick={add}
          data-testid="logs-add"
        />
      </FieldGroup>
    </>
  );
}
