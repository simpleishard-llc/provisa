// Copyright (c) 2026 Kenneth Stott
// Canary: e1b7a3c4-0d58-4f29-b6c2-7a94d5e81f03
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, type ReactNode } from "react";
import { ActionIcon, Group, Text, UnstyledButton } from "@mantine/core";
import { PanelRightClose } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Tip } from "../Tip";
import { readCollapsibleStates, writeCollapsibleState } from "./collapsibleState";
import "./collapsible.css";

/**
 * A panel beside what it explains, which closes to a thin bar on its inline end, its name read down
 * the bar, so what it stands beside takes the width. It opens as this viewer left it, kept under the
 * same key as an item of `Collapsibles`.
 */
export function SideFold({
  id,
  value,
  title,
  defaultOpen,
  testId,
  children,
}: {
  id: string;
  value: string;
  title: string;
  /** Open when this viewer has never opened or closed it. */
  defaultOpen: boolean;
  testId: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(() => readCollapsibleStates()[id]?.[value] ?? defaultOpen);
  const set = (next: boolean) => {
    setOpen(next);
    writeCollapsibleState(id, { [value]: next });
  };
  if (!open)
    return (
      <Tip text={t("collapsible.showPanel")} position="left">
        <UnstyledButton
          className="provisa-edge-bar provisa-side-fold-bar"
          aria-expanded={false}
          onClick={() => set(true)}
          data-testid={`${testId}-open`}
        >
          <span className="provisa-edge-bar__chevron" aria-hidden="true">
            ‹
          </span>
          <span className="provisa-edge-bar__title">{title}</span>
        </UnstyledButton>
      </Tip>
    );
  return (
    <section className="provisa-side-fold" aria-label={title} data-testid={testId}>
      <Group justify="space-between" wrap="nowrap" mb="xs">
        <Text component="h3" fw={600} size="sm" m={0}>
          {title}
        </Text>
        <Tip text={t("collapsible.hidePanel")} named position="left">
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            aria-label={t("collapsible.hidePanel")}
            aria-expanded
            onClick={() => set(false)}
            data-testid={`${testId}-close`}
          >
            <PanelRightClose size={16} aria-hidden />
          </ActionIcon>
        </Tip>
      </Group>
      {children}
    </section>
  );
}
