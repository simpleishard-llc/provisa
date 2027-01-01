// Copyright (c) 2026 Kenneth Stott
// Canary: 6d0c1f52-93ab-4e7e-8a41-5b7f20c9d36e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Button } from "@mantine/core";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

/** The way back to the list of agents, said as every list's detail says it (SplitPane). */
export function BackToAgents() {
  const { t } = useTranslation();
  return (
    <Button
      component={Link}
      to="/agents"
      variant="subtle"
      size="compact-xs"
      px={0}
      leftSection={<ArrowLeft size={14} aria-hidden />}
      data-testid="back-to-agents"
    >
      {t("tablesPage.backToList")}
    </Button>
  );
}
