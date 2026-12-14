// Copyright (c) 2026 Kenneth Stott
// Canary: d70f6e74-20d3-457d-b634-ab2f26fd11a3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Button, Center, Stack, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { openDemoAgain } from "../../lib/sandboxOver";

/**
 * REQ-2006: what a live demo's visitor sees where their sandbox is not this tab's to use. It says no
 * more about the sandbox than that it has ended or is open in another tab, and opens the demo again.
 */
export function SandboxOverPage({ demo }: { demo: string }) {
  const { t } = useTranslation();
  return (
    <Center mih="60vh" p="md">
      <Stack align="center" gap="md" w="100%" maw={520} data-testid="sandbox-over">
        <Title order={2} ta="center">
          {t("sandboxOverPage.title")}
        </Title>
        <Text c="dimmed" ta="center">
          {t("sandboxOverPage.body")}
        </Text>
        <Button onClick={() => openDemoAgain(demo)} data-testid="sandbox-over-open">
          {t("sandboxOverPage.openAgain")}
        </Button>
      </Stack>
    </Center>
  );
}
