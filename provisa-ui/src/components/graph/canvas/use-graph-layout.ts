// Copyright (c) 2026 Kenneth Stott
// Canary: 4c9d3e72-b1f8-4e2a-8c6d-f5a0b7e3d194
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useRef, useState, useCallback, useEffect, type MutableRefObject } from "react";
import { labelColor } from "../graph-model";
import type { GNode, GEdge } from "../graph-model";
import { swapToLayoutMetaEdges } from "../graph-clusters";
import type { ClusterLevel } from "../graph-clusters";
import type { CyInstance, CyLayoutOptions } from "../cytoscape-types";
import { FIT_MARGIN, LAYOUT_OPTIONS, type LayoutMode } from "./canvas-types";
import { idealEdgeLength } from "./edge-length";
import { anchoredPositions, computeLabelSizeRanges, applyNodeSize } from "./canvas-helpers";
import { getStored } from "../../../lib/browserStorage";
import { restyleCaptions } from "../graph-stylesheet";
import { fitWhole } from "../../provisa-graph/viewport";
import {
  LAYOUT_BUDGET_MS,
  MAX_CANDIDATES,
  countCrossings,
  edgeEnds,
  fewestCrossings,
  layoutCandidate,
  offscreenCopy,
} from "./layout-crossings";

interface GraphLayoutRefs {
  cyRef: MutableRefObject<CyInstance | null>;
  layoutRunningRef: MutableRefObject<boolean>;
  activeLayoutRef: MutableRefObject<{ stop: () => void } | null>;
  anchoredRef: MutableRefObject<Set<string>>;
  portEdgesAddedRef: MutableRefObject<boolean>;
  nodesRef: MutableRefObject<Map<string, GNode>>;
  edgesRef: MutableRefObject<Map<string, GEdge>>;
  overlayEdgesRef: MutableRefObject<Map<string, GEdge>>;
  collapsedClustersRef: MutableRefObject<Set<string>>;
  clusterLevelRef: MutableRefObject<ClusterLevel>;
  sizeByPropertyRef: MutableRefObject<Record<string, string>>;
  colorOverridesRef: MutableRefObject<Record<string, string>>;
  sizeMultiplierRef: MutableRefObject<Record<string, number>>;
  sizeOverridesRef: MutableRefObject<Record<string, number>>;
  computeHullsRef: MutableRefObject<() => void>;
}

export function useGraphLayout({
  cyRef,
  layoutRunningRef,
  activeLayoutRef,
  anchoredRef,
  portEdgesAddedRef,
  nodesRef,
  edgesRef,
  overlayEdgesRef,
  collapsedClustersRef,
  clusterLevelRef,
  sizeByPropertyRef,
  colorOverridesRef,
  sizeMultiplierRef,
  sizeOverridesRef,
  computeHullsRef,
}: GraphLayoutRefs) {
  const [layoutMode, setLayoutMode] = useState<LayoutMode>("force");
  const layoutModeRef = useRef<LayoutMode>("force");
  const [edgeDistance, setEdgeDistance] = useState(() => {
    const saved = getStored("provisa.graph.edgeDistance");
    return saved ? Number(saved) : 80;
  });
  const edgeDistanceRef = useRef(edgeDistance);
  const nudgeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const nudgeHeldRef = useRef(false);
  const pendingNudgesRef = useRef(0);
  const pendingNudgeFreeNodesRef = useRef<Set<string> | undefined>(undefined);
  const nudgeLayoutRef = useRef<(freeNodes?: Set<string>, aggressive?: boolean) => void>(() => {});

  // ``firstOfResult``: the first layout of a result, which opens with the fewest edge crossings
  // found off screen (REQ-2381). A later layout keeps the layout mode it is given.
  const runLayout = useCallback(
    (mode?: LayoutMode, firstOfResult = false) => {
      const cy = cyRef.current;
      if (!cy) return;
      if (layoutRunningRef.current) return;
      layoutRunningRef.current = true;
      const m = mode ?? layoutModeRef.current;
      const anchored = anchoredRef.current;
      cy.nodes().forEach((n) => {
        if (anchored.has(n.id())) n.lock();
      });
      // For force mode with no edges, use grid — it fills the canvas rectangle optimally.
      // For force mode with edges, use fcose — clusters connected components.
      // For hierarchy mode, always use breadthfirst.
      let opts: CyLayoutOptions;
      if (cy.nodes().length === 0) {
        opts = { name: "null" } as CyLayoutOptions;
      } else if (m === "hierarchy") {
        opts = LAYOUT_OPTIONS.hierarchy;
      } else if (cy.edges().length === 0) {
        // No relationships — grid sorted by label so same-type nodes occupy the same rows.
        const labelOrder: string[] = [];
        const labelCount: Record<string, number> = {};
        cy.nodes().forEach((n) => {
          const lbl = n.data("label") as string;
          if (!(lbl in labelCount)) {
            labelOrder.push(lbl);
            labelCount[lbl] = 0;
          }
          labelCount[lbl]++;
        });
        const maxPerLabel = Math.max(...Object.values(labelCount), 1);
        const totalNodes = cy.nodes().length;
        const sqrtCols = Math.ceil(Math.sqrt(totalNodes));
        const cols = Math.min(maxPerLabel, sqrtCols);
        opts = {
          name: "grid",
          animate: false,
          fit: true,
          padding: 30,
          avoidOverlap: true,
          avoidOverlapPadding: 12,
          cols,
          sort: (a: { data: (k: string) => string }, b: { data: (k: string) => string }) => {
            const ai = labelOrder.indexOf(a.data("label"));
            const bi = labelOrder.indexOf(b.data("label"));
            return ai - bi;
          },
        } as CyLayoutOptions;
      } else {
        const inCluster = clusterLevelRef.current !== "none";
        opts = {
          ...LAYOUT_OPTIONS.force,
          idealEdgeLength: idealEdgeLength(edgeDistanceRef.current),
          // In cluster mode: higher nestingFactor shortens ideal edge length within compounds,
          // pulling cluster members together; higher repulsion spreads clusters apart.
          ...(inCluster ? { nestingFactor: 0.1, nodeRepulsion: () => 25000 } : {}),
          // The nodes the user dragged stay where they were put, and the rest lay out around them.
          fixedNodeConstraint: anchoredPositions(cy, anchored),
        } as CyLayoutOptions;
      }
      const applyStyles = () => {
        try {
          const labelSizeRange = computeLabelSizeRanges(cy, sizeByPropertyRef.current);
          cy.batch(() => {
            cy.nodes().forEach((node) => {
              if (node.data("_cluster")) return;
              if (node.data("_collapsed")) return;
              if (node.data("_port")) return;
              const lbl = node.data("label") as string;
              const n = node.data("_node") as GNode | undefined;
              const base = colorOverridesRef.current[lbl] ?? labelColor(lbl);
              node.style("background-color", base);
              applyNodeSize(
                node,
                lbl,
                n,
                sizeByPropertyRef.current,
                sizeOverridesRef.current,
                sizeMultiplierRef.current,
                labelSizeRange,
              );
              if (anchoredRef.current.has(node.id() as string)) node.addClass("pinned");
              else node.removeClass("pinned");
            });
            // A caption fits or goes beneath its node by the node's new width.
            restyleCaptions(cy);
          });
        } catch {
          /* cy may have been destroyed */
        }
      };
      const releaseRun = () => {
        try {
          cy.nodes().forEach((n) => {
            if (anchored.has(n.id())) n.unlock();
          });
        } catch {
          /* cy may have been destroyed */
        }
        layoutRunningRef.current = false;
      };

      const startLayout = (layoutOpts: CyLayoutOptions) => {
        const layout = cy.layout(layoutOpts);
        activeLayoutRef.current = layout;
        const safetyTimer = setTimeout(() => {
          applyStyles();
          releaseRun();
          try {
            // A laid-out graph opens fitted whole, which a resize keeps (REQ-2277).
            fitWhole(cy, FIT_MARGIN);
          } catch {
            /* cy may have been destroyed */
          }
        }, 1000);
        layout.one("layoutstop", () => {
          clearTimeout(safetyTimer);
          applyStyles();
          releaseRun();
          try {
            // A laid-out graph opens fitted whole, which a resize keeps (REQ-2277).
            fitWhole(cy, FIT_MARGIN);
          } catch {
            /* cy may have been destroyed */
          }
        });
        layout.run();
      };

      if (!firstOfResult || opts.name !== "fcose") {
        startLayout(opts);
        return;
      }
      // The first layout of a result (REQ-2381): candidates are laid out on an off-screen copy,
      // one per turn of the page, and the graph stays hidden until the one with the fewest
      // crossings is applied, in one step, so no candidate is ever painted.
      cy.batch(() => cy.elements().style("visibility", "hidden"));
      const copy = offscreenCopy(cy);
      const ends = edgeEnds(copy);
      let stopped = false;
      const search = {
        stop: () => {
          stopped = true;
        },
      };
      activeLayoutRef.current = search;
      void fewestCrossings({
        maxCandidates: MAX_CANDIDATES,
        budgetMs: LAYOUT_BUDGET_MS,
        now: () => performance.now(),
        candidate: (seed) => layoutCandidate(copy, opts, seed),
        crossings: (positions) => countCrossings(positions, ends),
        nextTurn: () => new Promise((resolve) => setTimeout(resolve, 0)),
        cancelled: () => stopped || cy.destroyed() || activeLayoutRef.current !== search,
      }).then((best) => {
        copy.destroy();
        // The canvas was rebuilt or closed: the drawing that replaced it lays itself out.
        if (cy.destroyed()) return;
        cy.batch(() => cy.elements().removeStyle("visibility"));
        // Stopped (the context menu's unfix): what stopped it lays the graph out.
        if (best === null) return;
        startLayout({ name: "preset", positions: best.layout, animate: false, fit: false });
      });
    },
    [
      cyRef,
      layoutRunningRef,
      activeLayoutRef,
      anchoredRef,
      clusterLevelRef,
      sizeByPropertyRef,
      colorOverridesRef,
      sizeMultiplierRef,
      sizeOverridesRef,
    ],
  );

  const nudgeLayout = useCallback(
    (freeNodes?: Set<string>, aggressive = false) => {
      const cy = cyRef.current;
      if (!cy) return;
      if (layoutRunningRef.current) return;
      if (cy.edges().length === 0 || layoutModeRef.current === "hierarchy") {
        runLayout();
        return;
      }
      layoutRunningRef.current = true;
      try {
        // Remove port nodes + port meta-edges before nudge so they don't consume layout space
        // or show edges at stale positions during animation. Restore layout meta-edges so fcose
        // has correct cross-cluster attraction forces during the nudge.
        if (portEdgesAddedRef.current && clusterLevelRef.current !== "none") {
          swapToLayoutMetaEdges(
            cy,
            nodesRef.current,
            edgesRef.current,
            clusterLevelRef.current as Exclude<ClusterLevel, "none">,
            overlayEdgesRef.current,
            collapsedClustersRef.current,
          );
          portEdgesAddedRef.current = false;
        }
        const anchored = anchoredRef.current;
        // When anchored nodes exist (user-dragged group), lock them in place and use
        // gravity=0 so FCose doesn't pull them toward (0,0). Edge forces alone will
        // attract connected clusters toward the pinned group.
        const gravityValue = anchored.size > 0 ? 0 : 0.25;
        // When freeNodes is provided, lock everything except those nodes (and unlock anchored after)
        const tempLocked = new Set<string>();
        cy.nodes().forEach((n) => {
          const id = n.id() as string;
          if (freeNodes && !freeNodes.has(id)) {
            if (!n.locked()) {
              n.lock();
              tempLocked.add(id);
            }
          } else if (anchored.has(id)) {
            n.lock();
          }
        });
        const opts = {
          ...LAYOUT_OPTIONS.force,
          idealEdgeLength: idealEdgeLength(edgeDistanceRef.current),
          randomize: false,
          animate: true,
          animationDuration: aggressive ? 2000 : 600,
          animationEasing: "ease-out" as const,
          numIter: aggressive ? 6000 : 900,
          gravity: gravityValue,
          fit: false,
          // Prevent FCose component packing from repositioning the entire component
          // containing anchored (locked) nodes, which would override their locked positions
          // and displace the dragged group off-screen after centroid shift.
          packComponents: false,
          // Locking alone does not hold a node in fcose's simulation (anchoredPositions).
          fixedNodeConstraint: anchoredPositions(cy, anchored),
        } as CyLayoutOptions;
        const layout = cy.layout(opts);
        activeLayoutRef.current = layout;
        const applyStylesNudge = () => {
          try {
            const labelSizeRange = computeLabelSizeRanges(cy, sizeByPropertyRef.current);
            cy.batch(() => {
              cy.nodes().forEach((node) => {
                if (node.data("_cluster")) return;
                if (node.data("_port")) return;
                const lbl = node.data("label") as string;
                const n = node.data("_node") as GNode | undefined;
                const base = colorOverridesRef.current[lbl] ?? labelColor(lbl);
                node.style("background-color", base);
                applyNodeSize(
                  node,
                  lbl,
                  n,
                  sizeByPropertyRef.current,
                  sizeOverridesRef.current,
                  sizeMultiplierRef.current,
                  labelSizeRange,
                );
                if (anchoredRef.current.has(node.id() as string)) node.addClass("pinned");
                else node.removeClass("pinned");
              });
              restyleCaptions(cy);
            });
          } catch {
            /* cy may have been destroyed */
          }
        };
        const animDuration = aggressive ? 2000 : 600;
        const releaseNudge = () => {
          try {
            tempLocked.forEach((id) => {
              const n = cy.$id(id);
              if (n.length > 0) n.unlock();
            });
            cy.nodes().forEach((n) => {
              if (anchored.has(n.id())) n.unlock();
            });
          } catch {
            /* cy may have been destroyed */
          }
          layoutRunningRef.current = false;
          if (nudgeHeldRef.current) {
            nudgeLayoutRef.current(undefined, true);
          } else if (pendingNudgesRef.current > 0) {
            pendingNudgesRef.current -= 1;
            nudgeLayoutRef.current(pendingNudgeFreeNodesRef.current);
          } else {
            // layoutstop may fire before animation finishes; final realign after animation settles
            setTimeout(() => {
              if (!layoutRunningRef.current) computeHullsRef.current();
            }, animDuration + 50);
          }
        };
        const safetyTimerNudge = setTimeout(
          () => {
            applyStylesNudge();
            releaseNudge();
          },
          aggressive ? 3000 : 1000,
        );
        layout.one("layoutstop", () => {
          clearTimeout(safetyTimerNudge);
          applyStylesNudge();
          releaseNudge();
        });
        layout.run();
      } catch (err) {
        // Free the layout lock, and let the failure be seen: swallowing it here is how a nudge
        // that never ran went unnoticed.
        layoutRunningRef.current = false;
        throw err;
      }
    },
    [
      runLayout,
      cyRef,
      layoutRunningRef,
      activeLayoutRef,
      anchoredRef,
      portEdgesAddedRef,
      nodesRef,
      edgesRef,
      overlayEdgesRef,
      collapsedClustersRef,
      clusterLevelRef,
      sizeByPropertyRef,
      colorOverridesRef,
      sizeMultiplierRef,
      sizeOverridesRef,
      computeHullsRef,
    ],
  );

  // A dragged node pulls what it is related to, which the nudge settles without moving the camera.
  // With no relationships, or in hierarchy mode, the nudge is a whole layout, which fits the graph
  // again: there the other nodes stay where they stand.
  const settleAfterDrag = useCallback(() => {
    const cy = cyRef.current;
    if (!cy || cy.edges().length === 0 || layoutModeRef.current === "hierarchy") return;
    pendingNudgesRef.current = 2;
    pendingNudgeFreeNodesRef.current = undefined;
    nudgeLayoutRef.current();
  }, [cyRef]);

  // Keep ref in sync so the cytoscape "free" event always calls the latest nudgeLayout
  useEffect(() => {
    nudgeLayoutRef.current = nudgeLayout;
  }, [nudgeLayout]);

  const toggleLayout = useCallback(() => {
    setLayoutMode((prev) => {
      const next: LayoutMode = prev === "force" ? "hierarchy" : "force";
      layoutModeRef.current = next;
      runLayout(next);
      return next;
    });
  }, [runLayout]);

  return {
    layoutMode,
    edgeDistance,
    setEdgeDistance,
    edgeDistanceRef,
    nudgeTimerRef,
    nudgeHeldRef,
    pendingNudgesRef,
    nudgeLayoutRef,
    runLayout,
    nudgeLayout,
    settleAfterDrag,
    toggleLayout,
  };
}
