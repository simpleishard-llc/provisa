// Copyright (c) 2026 Kenneth Stott
// Canary: 2b9d4e71-5a08-4c63-9f1e-8d37c0a6b512
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the one pin control every authoring surface and object page uses. A press keeps the
// current item -- a query with its language, or a view, metric or report -- in the signed-in
// person's pins on the server, under `label`; it is renamed and removed from My pins in the user
// menu. A pin is a person's, so a deployment that signs nobody in shows no pin control.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Pin as PinIcon } from "lucide-react";
import { createPin, type PinTarget } from "../api/pins";
import { useAuth } from "../context/AuthContext";
import { Tip } from "./Tip";

interface PinButtonProps {
  /** The label the pin is kept under. */
  label: string;
  /** What is pinned; null while there is nothing to pin (an empty editor). */
  target: PinTarget | null;
  "data-testid": string;
}

export function PinButton({ label, target, "data-testid": testId }: PinButtonProps) {
  const { t } = useTranslation();
  const { authEnabled } = useAuth();
  const [saving, setSaving] = useState(false);
  if (!authEnabled) return null;

  const pin = async () => {
    if (target === null) return;
    setSaving(true);
    try {
      const kept = await createPin(label, target);
      notifications.show({ message: t("pins.pinned", { label: kept.label }) });
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Tip text={t("pins.pinThis")} named>
      <ActionIcon
        variant="subtle"
        size="sm"
        aria-label={t("pins.pinThis")}
        disabled={target === null}
        loading={saving}
        onClick={(e) => {
          // Inside a clickable row or panel head, the press is the button's alone.
          e.stopPropagation();
          void pin();
        }}
        data-testid={testId}
      >
        <PinIcon size={14} aria-hidden />
      </ActionIcon>
    </Tip>
  );
}
