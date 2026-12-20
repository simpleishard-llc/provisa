// Copyright (c) 2026 Kenneth Stott
// Canary: 1d6f8a42-5c93-4e27-b8a1-0f4e7c2d9b63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: the command palette's own spotlight store, so it opens and closes apart from
// any other spotlight, and the key that opens it on every screen.

import { createSpotlight } from "@mantine/spotlight";

export const [paletteStore, palette] = createSpotlight();

/** The key that opens it, on every screen (rule 14). */
export const PALETTE_SHORTCUT = "mod + K";

/** How long typing rests before the name search is asked. */
export const SEARCH_DELAY_MS = 150;
