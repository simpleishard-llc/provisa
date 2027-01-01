// Copyright (c) 2026 Kenneth Stott
// Canary: 38f1557a-a3ca-4ef8-9b5a-415442fdcb74
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: ErdPanel as a place shows it (Tables unless a test names another), with that place's own
// options, for the tests that draw the panel by itself.

import type { ComponentProps } from "react";
import { ErdPanel } from "../components/erd/ErdPanel";
import { useErdOptions, type ErdPlace } from "../components/erd/useErdOptions";

type Props = Omit<ComponentProps<typeof ErdPanel>, "place" | "options" | "onOptions">;

export function ErdPanelAt({ place = "tables", ...rest }: Props & { place?: ErdPlace }) {
  const [options, onOptions] = useErdOptions(place);
  return <ErdPanel {...rest} place={place} options={options} onOptions={onOptions} />;
}
