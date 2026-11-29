// Copyright (c) 2026 Kenneth Stott
// Canary: 7c3e91a8-5d2f-4b06-9e14-a8f7d3b20c65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2369: the key hint a dialog's button shows.

import { Kbd } from "@mantine/core";

/** The key hint a button shows. */
export function KeyHint({ keys, testId }: { keys: string; testId?: string }) {
  return (
    <Kbd size="xs" aria-hidden="true" data-testid={testId} className="modal-key-hint">
      {keys}
    </Kbd>
  );
}
