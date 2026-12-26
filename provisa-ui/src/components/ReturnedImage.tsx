// Copyright (c) 2026 Kenneth Stott
// Canary: 76cd7abd-9a0c-4db9-832c-ae4f606e9fdd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: an image a command or an agent returned, over its caption.

import { Box, Image, Text } from "@mantine/core";
import type { AgentImage } from "../hooks/useMcpChat";

export function ReturnedImage({ image }: { image: AgentImage }) {
  return (
    <Box data-testid="returned-image">
      <Image
        src={`data:${image.media_type};base64,${image.content}`}
        alt={image.caption}
        radius="sm"
        maw="100%"
        w="auto"
      />
      {image.caption !== "" && (
        <Text size="xs" c="dimmed" mt={4}>
          {image.caption}
        </Text>
      )}
    </Box>
  );
}
