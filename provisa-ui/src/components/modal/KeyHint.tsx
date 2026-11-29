// Copyright (c) 2026 Kenneth Stott
// Canary: 0e251a44-2d26-4e72-b23b-64a96ac9ef76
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
