// Copyright (c) 2026 Kenneth Stott
// Canary: c71b5e92-4a08-4d36-9f27-e0a6b3d8152c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: the page toolbar's control swapping the ERD with the list, filled while the view is on,
// as the Ontology view's is.

import { ActionIcon } from "@mantine/core";
import { Network } from "lucide-react";
import type { ErdFocus } from "./erd-focus";
import { useErdView } from "./useErdView";

const TOUR = { tables: "tables", relationships: "rels", entities: "entities" } as const;

/** The ERD view's on/off icon. What it draws is the page header's command description
 *  (PageCommand), so the icon carries no card of its own. */
export function ErdToggle({
  page,
  label,
  focusing,
}: {
  page: "tables" | "relationships" | "entities";
  label: string;
  /** REQ-2459: what it opens narrowed to: the entity the page has open. */
  focusing?: ErdFocus;
}) {
  const { on, setOn } = useErdView();
  return (
    <ActionIcon
      data-tour={`${TOUR[page]}-erd`}
      data-testid={`${page}-erd-toggle`}
      variant={on ? "light" : "subtle"}
      aria-label={label}
      aria-pressed={on}
      onClick={() => setOn(!on, focusing)}
    >
      <Network size={14} />
    </ActionIcon>
  );
}
