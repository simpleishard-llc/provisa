// Copyright (c) 2026 Kenneth Stott
// Canary: cb515eec-c39f-46c4-9bcc-8963894148bd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { GraphSpec } from "./model";

/** REQ-2368: the most nodes a capped graph draws (one passing `overCap`, the ERD first). Over it
 * nothing is drawn and the canvas says how many the graph holds against this, with the view's ways
 * down. One value, so every graph that adopts the cap draws the same most. */
export const GRAPH_NODE_CAP = 300;

/** The nodes a graph would draw, against GRAPH_NODE_CAP: its boxes, a fold node included. */
export const graphNodeCount = (graph: GraphSpec): number => graph.nodes.length;
