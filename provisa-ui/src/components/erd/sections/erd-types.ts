// Copyright (c) 2026 Kenneth Stott
// Canary: 5558a53e-2137-4b66-b1ec-95bfb1d97b7f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { MutableRefObject, ReactNode } from "react";
import type { ListedTable, Relationship, Domain } from "../../../types/admin";
import type { LayoutArrangement } from "../../../api/erdLayouts";
import type { EntityTables } from "../../../api/entities";
import type { ErdNarrowing } from "../erd-focus";
import type { ErdOptions, ErdPlace } from "../useErdOptions";
import type { ErdOpens } from "../useErdOpens";
import type { ErdPlaces } from "../erd-saved-layout";
import type { ShowWithdrawn } from "../../provisa-graph/GraphOptionsBar";

export interface ErdPanelProps {
  /** REQ-2459: where the diagram is shown, by which its own choices are kept. */
  place: ErdPlace;
  /** What its bar sets (useErdOptions), and a change the reader makes to it. */
  options: ErdOptions;
  onOptions: (change: Partial<ErdOptions>) => void;
  /** REQ-2459: what each table is to the entities; null while the view is Tables and none is asked
   * for. */
  entities?: EntityTables | null;
  /** REQ-2459: the entities a focus narrows the diagram to; null for none. */
  narrowing?: ErdNarrowing | null;
  /** REQ-2459: the entities a link asks to expand, "all" for every one; null when it asks
   * nothing. */
  expanded?: string | null;
  /** Reports the expanded entities, "all" when every one is. */
  onExpanded?: (expanded: string[] | "all") => void;
  /** REQ-2459: the entities whose box is highlighted: the one whose detail panel is open. */
  highlightEntities?: string[];
  onEntityClick?: (name: string) => void;
  /** The domains a link asks to collapse, "all" for every one; null when it asks nothing. */
  collapsed?: string | null;
  /** Reports the collapsed domains, "all" when every visible one is. */
  onCollapsed?: (collapsed: string[] | "all") => void;
  tables: ListedTable[];
  relationships: Relationship[];
  domains: Domain[];
  // Domains to render, driven by the host's filter or focus. Null means unfiltered (show all).
  checkedDomains: Set<string> | null;
  // REQ-2187: the tables highlighted and fitted into view.
  highlightTableIds?: number[];
  // The relationship whose detail panel is open: its line highlighted and fitted into view.
  highlightRelationshipIds?: string[];
  // The page's filter box: what matches is marked and the rest dimmed, nothing rebuilt.
  search?: string;
  // What a click opens for this reader (useErdOpens): the diagram offers no click on the rest.
  opens: ErdOpens;
  onTableClick: (tableId: number, tableName: string) => void;
  // A line in the diagram clicked: a host with no use for it leaves it out.
  onRelationshipClick?: (relationshipId: string) => void;
  // REQ-2189: the saved layout shown, or the diagram favorite opened (REQ-2425); null for
  // Automatic; a new one (by identity) is applied.
  savedLayout?: LayoutArrangement | null;
  // REQ-2189: the reader edited the arrangement -- moved, resized, collapsed, or set an option.
  onArrange?: () => void;
  // REQ-2189: set to a reader of the diagram's places, for a save; null before the canvas is.
  placesRef?: MutableRefObject<(() => ErdPlaces | null) | null>;
  /** What `placesRef` reads changed. Kept stable. */
  onPlaces?: () => void;
  // REQ-2189: the Layout menu, first in the bar.
  layoutMenu?: ReactNode;
  // REQ-2189: drawn over the canvas (the tables new since the layout was saved).
  overlay?: ReactNode;
  // REQ-1921: the Show withdrawn switch, for a person who may preview withdrawn objects.
  withdrawn?: ShowWithdrawn;
  // REQ-2368: what the canvas says when the tables drawn are over the graph's node cap.
  overCap?: (count: number, cap: number) => ReactNode;
}
