// Copyright (c) 2026 Kenneth Stott
// Canary: c5df4c58-5c41-4039-b4ea-21cdb1b5ab09
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { Group, Loader, Paper, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import {
  comesBack,
  serverStarting,
  startingSentence,
  subscribeServerStarting,
} from "../lib/serverStarting";

/**
 * REQ-1579: the app-wide "the server is starting" (being updated, out of hours) notice, in the front server's
 * translated sentence, on every route while a request waits for the server or was not sent.
 *
 * Not a dialog: what is already on the page (a result, a statement being written) stays usable.
 */
export function ServerStartingBanner() {
  // Read on every render: a change of language words the sentence again.
  useTranslation();
  const [answer, setAnswer] = useState(serverStarting);

  useEffect(() => subscribeServerStarting(setAnswer), []);

  if (answer === null) return null;

  return (
    <Paper
      withBorder
      shadow="md"
      p="sm"
      radius="md"
      pos="fixed"
      bottom={16}
      right={16}
      role="status"
      style={{ zIndex: 400, maxWidth: 380 }}
      data-testid="server-starting-banner"
    >
      <Group gap="sm" wrap="nowrap" align="flex-start">
        {comesBack(answer) && <Loader size="sm" mt={2} />}
        <Text size="sm">{startingSentence(answer)}</Text>
      </Group>
    </Paper>
  );
}
