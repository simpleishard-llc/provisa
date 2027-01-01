// Copyright (c) 2026 Kenneth Stott
// Canary: 58d07c3e-b91f-4e26-a4d8-c6f3150e7b9a
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: a source whose database's log a Logs source has been reading is offered that log, above
// its settings: attached, the log is the source's own, with its table, rows and read position.

import { useState } from "react";
import { Alert, Button, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { PanelStrip } from "../../components/list/PanelBody";
import { useAttachLog } from "../../hooks/useAdminQueries";
import { useHeldLogs } from "./useHeldLogs";

interface Props {
  sourceId: string;
  /** Called once the log was attached: the source as it stands is read again. */
  onAttached: () => void;
}

export function HeldLogOffer({ sourceId, onAttached }: Props) {
  const { t } = useTranslation();
  const { offer, again } = useHeldLogs(sourceId);
  const { attachLog, loading } = useAttachLog();
  const [refused, setRefused] = useState<string | null>(null);
  if (!offer) return null;
  const attach = async () => {
    setRefused(null);
    const said = await attachLog(sourceId, offer.logs_source);
    if (!said.success) {
      setRefused(said.message);
      return;
    }
    again();
    onAttached();
  };
  return (
    <PanelStrip>
      <Alert color="blue" data-testid="held-log-offer">
        <Text size="sm">{t("logsFields.offer", { source: offer.logs_source })}</Text>
        <Button
          data-changes="true"
          size="xs"
          mt="xs"
          onClick={attach}
          loading={loading}
          data-testid="held-log-attach"
        >
          {t("logsFields.attach")}
        </Button>
        {refused && (
          <Text size="sm" c="red" mt="xs">
            {refused}
          </Text>
        )}
      </Alert>
    </PanelStrip>
  );
}
