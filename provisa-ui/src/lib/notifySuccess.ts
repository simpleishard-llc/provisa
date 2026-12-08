// Copyright (c) 2026 Kenneth Stott
// Canary: df1f8bb5-fcda-43b6-8b9a-c21cc3790dc3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ReactNode } from "react";
import { notifications } from "@mantine/notifications";

/** How long a success toast stays before it closes by itself (REQ-2386). */
export const SUCCESS_TOAST_MS = 4000;

/**
 * REQ-2386: a confirmation that an action succeeded (Saved, Deleted, Sent, Copied and the like) is a
 * green toast through the app's one <Notifications /> (main.tsx). It closes by itself and never moves
 * the page. Errors, warnings and standing status stay inline.
 */
export function notifySuccess(message: ReactNode, title?: ReactNode): void {
  notifications.show({
    color: "green",
    ...(title === undefined ? {} : { title }),
    message,
    autoClose: SUCCESS_TOAST_MS,
  });
}
