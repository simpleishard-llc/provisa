// Copyright (c) 2026 Kenneth Stott
// Canary: f0d2aec1-0ec0-4832-82bb-f3d56ef33930
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ReactNode } from "react";
import { Center, Group, Paper, Stack, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { BrandMark } from "./BrandMark";

/** The standalone card of the pages shown outside the app: the brand, its line, and the content. */
export function LandingCard({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  return (
    <Center mih="100vh" p="md">
      <Stack align="center" gap="lg" style={{ width: "100%", maxWidth: 420 }}>
        <Group gap="sm" align="center">
          <BrandMark size={40} />
          <Title order={1}>{t("navBar.brand")}</Title>
        </Group>
        <Text c="dimmed" ta="center">
          {t("landingPage.tagline")}
        </Text>
        <Paper withBorder radius="md" p="lg" style={{ width: "100%" }}>
          {children}
        </Paper>
      </Stack>
    </Center>
  );
}
