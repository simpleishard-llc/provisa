// Copyright (c) 2026 Kenneth Stott
// Canary: 1689684b-e41a-4cb1-ad73-87872bf0c920
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useCallback } from "react";
import { Copy, Check } from "lucide-react";
import { ActionIcon } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { HOVER_BAR_ICON } from "./HoverBar";
import { Tip } from "./Tip";

interface CopyButtonProps {
  text: string;
  size?: number;
  className?: string;
  hint?: string;
  children?: React.ReactNode;
  testId?: string;
}

export function CopyButton({
  text,
  size = 11,
  className,
  hint,
  children,
  testId = "copy-button",
}: CopyButtonProps) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);

  const handleClick = useCallback(() => {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [text]);

  const label = copied ? t("copyButton.copied") : (hint ?? t("copyButton.copy"));

  return (
    <Tip text={label} named>
      <ActionIcon
        type="button"
        variant="transparent"
        className={className}
        aria-label={label}
        data-testid={testId}
        onClick={handleClick}
      >
        {children ?? (copied ? <Check size={size} /> : <Copy size={size} />)}
      </ActionIcon>
    </Tip>
  );
}

/** The copy button that stands beside other icon buttons, at their size and colour (hover-bar.css):
 *  in a HoverBar, or on its own in a line of controls. */
export function CopySymbolButton({
  text,
  className,
  title,
  testId = "copy-symbol-button",
}: {
  text: string;
  className?: string;
  title?: string;
  testId?: string;
}) {
  return (
    <CopyButton
      text={text}
      size={HOVER_BAR_ICON}
      className={`quiet-icon-btn${className ? ` ${className}` : ""}`}
      hint={title}
      testId={testId}
    />
  );
}
