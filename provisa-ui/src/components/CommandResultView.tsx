// Copyright (c) 2026 Kenneth Stott
// Canary: 2f86d0be-7a43-4c19-8e5d-90b3f1c6a72e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A command's result in the command's own template (REQ-2466), in Provisa's chat: the chat's own
// TemplateView (@provisa/agent-react) in the UI's language and style.

import { Box } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { TemplateView } from "../../packages/agent-react/src/index";
import type { TemplateArtifact } from "../hooks/useMcpChat";

export function CommandResultView({ artifact }: { artifact: TemplateArtifact }) {
  const { t, i18n } = useTranslation();
  return (
    <Box mt="xs">
      <TemplateView
        artifact={artifact}
        title={t("chatPanel.commandResult", { name: artifact.name })}
        locale={i18n.language}
        style={{
          display: "block",
          width: "100%",
          border: "1px solid var(--mantine-color-default-border)",
          borderRadius: "var(--mantine-radius-sm)",
          background: "white",
        }}
      />
    </Box>
  );
}
