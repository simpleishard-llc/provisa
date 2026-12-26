// Copyright (c) 2026 Kenneth Stott
// Canary: 9c4e2b71-0d5a-4f8e-b36c-5a1f7e2d9c08
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2431: a query's own commands, Copy and Open in its editor, floating over the panel that shows
// it (the one HoverBar): on the answer and on each language's tab. The panel is the bar's host.

import { useTranslation } from "react-i18next";
import { SquareArrowOutUpRight } from "lucide-react";
import { CopySymbolButton } from "../../components/CopyButton";
import { HOVER_BAR_ICON, HoverBar, HoverBarButton } from "../../components/HoverBar";
import { TARGET_LABELS, type Target } from "./answer";

export function QueryCommands({
  target,
  query,
  onOpen,
  label,
  copyTestId,
  openTestId,
}: {
  target: Target;
  query: string;
  onOpen: (target: Target, query: string) => void;
  /** The bar's name, for the panel it stands over. */
  label: string;
  copyTestId: string;
  openTestId: string;
}) {
  const { t } = useTranslation();
  const name = TARGET_LABELS[target];
  return (
    <HoverBar label={label}>
      <CopySymbolButton
        text={query}
        title={t("nlPage.copyQuery", { label: name })}
        testId={copyTestId}
      />
      <HoverBarButton
        label={t("nlPage.openIn", { label: name })}
        icon={<SquareArrowOutUpRight size={HOVER_BAR_ICON} />}
        onClick={() => onOpen(target, query)}
        testId={openTestId}
      />
    </HoverBar>
  );
}
