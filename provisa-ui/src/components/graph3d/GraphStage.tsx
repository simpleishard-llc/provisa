// Copyright (c) 2026 Kenneth Stott
// Canary: 7d3a9e15-2b6c-4f81-9e4a-0c5d8b2f6e39
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2128: the data product graph's canvas — the scene loaded on first use, redrawn as the graph
// shown changes, with its hover card and legend.

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { useTranslation } from "react-i18next";
import {
  Stage3D,
  TIP_GAP,
  type CameraCommand,
  type ViewControls,
} from "../../pages/tables/profile3d/Stage3D";
import { useLazyScene } from "../../pages/tables/profile3d/useLazyScene";
import type { GraphData, LayoutKind, NodeType } from "./graphModel";
import type { GraphHover, GraphScene } from "./graphScene";
import { useCameraMemory } from "./useCameraMemory";
import { GroundIcon } from "../GroundIcon";
import { ROLE_MARK, kindKey, labelClass, lookColour, nodeLook, type Look } from "./nodeLook";
import { classCards, hasClassCard, hoverBody } from "./hoverBody";
import { tabLeaves } from "../keepFocusIn";
import { stepNode } from "../provisa-graph/keyNodes";
import { TIP_LINGER_MS } from "../provisa-graph/tipLinger";
import type { SourcesByEntity } from "./entitySources";
import { GLYPH_OUTLINE, glyphClip, glyphPoints } from "./glyph";

export interface StageState {
  graph: GraphData;
  at: Map<string, [number, number, number]>;
  /** Changes when the graph is laid out afresh (a preset), so the camera is reset to fit it. */
  frame: number | string;
  /** REQ-2174: drawn in 2D -- laid out flat, through a face-on orthographic camera. */
  flat: boolean;
  /** REQ-2174: laid out in layers, where lateral edges are drawn as arcs over the rest. */
  layout: LayoutKind;
  selected: string | null;
  setSelected: (id: string) => void;
  hover: GraphHover | null;
  setHover: (h: GraphHover | null) => void;
  rotate: boolean;
  setRotate: (on: boolean) => void;
  /** Whether the floor grid is drawn. */
  grid: boolean;
  /** The entities' confirmed sources (REQ-2459): what a line's card calls it. Null: not read. */
  sources: SourcesByEntity | null;
}

/** A card, and where it stands on a stage of that size. */
interface TipAt {
  h: GraphHover;
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The legend's order; it lists only the node types drawn. */
const LEGEND: NodeType[] = [
  "product",
  "domain",
  "table",
  "column",
  "command",
  "checker",
  "profile",
  "term",
  "tag",
  "relation",
];

export function GraphStage({
  s,
  command,
  exportName,
  testId,
  controls,
  bare = false,
  refit = 0,
  remember,
}: {
  s: StageState;
  command: CameraCommand | null;
  /** REQ-2239: changes when the canvas has changed width (its side panel hidden or shown), so the
   * graph is fitted to it again. */
  refit?: number;
  /** REQ-2239: what the camera is remembered as (useCameraMemory). */
  remember?: string;
  /** What the view's exports are named after (the graph and its view). */
  exportName: string;
  testId: string;
  controls: ViewControls;
  /** A glance only (a card): no controls or hint (Stage3D). */
  bare?: boolean;
}) {
  const { t } = useTranslation();
  const latest = useRef(s);
  useEffect(() => {
    latest.current = s;
  });
  const [tip, setTip] = useState<TipAt | null>(null);
  const [tipEl, setTipEl] = useState<HTMLDivElement | null>(null);
  // What the scene's own callbacks, bound once, read of the card shown.
  const held = useRef(tip);
  const linger = useRef<ReturnType<typeof setTimeout> | null>(null);
  const keepTip = useCallback(() => {
    if (linger.current !== null) clearTimeout(linger.current);
    linger.current = null;
  }, []);
  useEffect(() => keepTip, [keepTip]);
  const showTip = useCallback(
    (next: TipAt | null) => {
      keepTip();
      held.current = next;
      setTip(next);
      latest.current.setHover(next?.h ?? null);
    },
    [keepTip],
  );
  /** Whether ``h``'s card holds links (REQ-2141): it stands where it opened, and stays a moment once
   * the pointer leaves its node, so the pointer can reach it. */
  const stays = (h: GraphHover) =>
    h.kind === "node" && latest.current.graph.nodes.some((n) => n.id === h.id && hasClassCard(n));
  const { wrapRef, canvasRef, labelsRef, scene, error } = useLazyScene<GraphScene>(
    (canvas, labels, theme) =>
      import("./graphScene").then(({ GraphScene }) => {
        const sc = new GraphScene(
          canvas,
          labels,
          {
            onHover: (h, x, y) => {
              const now = held.current;
              if (now !== null && stays(now.h)) {
                if (h === null) {
                  if (linger.current === null)
                    linger.current = setTimeout(() => showTip(null), TIP_LINGER_MS);
                  return;
                }
                if (h.kind === now.h.kind && h.id === now.h.id) return keepTip();
              }
              showTip(
                h ? { h, x, y, width: canvas.clientWidth, height: canvas.clientHeight } : null,
              );
            },
            onSelect: (h) => {
              if (h.kind === "node") latest.current.setSelected(h.id);
            },
            onUserMove: () => latest.current.setRotate(false),
          },
          theme,
          (grounding) => t(`glossaryTab.groundingEdge_${grounding}`),
        );
        sc.setFlat(latest.current.flat);
        sc.setArcs(latest.current.layout === "layered");
        sc.setGrid(latest.current.grid);
        sc.setData(latest.current.graph, latest.current.at, true);
        return sc;
      }),
  );
  const drawn = useRef<{
    graph: GraphData;
    at: Map<string, [number, number, number]>;
    frame: number | string;
    flat: boolean;
    layout: LayoutKind;
  } | null>(null);
  useEffect(() => {
    if (!scene) return;
    const was = drawn.current;
    drawn.current = { graph: s.graph, at: s.at, frame: s.frame, flat: s.flat, layout: s.layout };
    // A new graph, or the same graph laid out anew (the attraction moved), is drawn again.
    if (was === null || (was.graph === s.graph && was.at === s.at)) return;
    // Into or out of 2D the layout changes too, and the camera is reset to the new one.
    scene.setFlat(s.flat);
    scene.setArcs(s.layout === "layered");
    // A new layout kind (Force to Layered) is fitted afresh too: it faces another way.
    scene.setData(
      s.graph,
      s.at,
      was.frame !== s.frame || was.flat !== s.flat || was.layout !== s.layout,
    );
  }, [scene, s.graph, s.at, s.frame, s.flat, s.layout]);
  useEffect(() => scene?.setSelected(s.selected), [scene, s.selected]);
  useEffect(() => scene?.setHover(s.hover), [scene, s.hover]);
  useEffect(() => scene?.setRotate(s.rotate), [scene, s.rotate]);
  useEffect(() => scene?.setGrid(s.grid), [scene, s.grid]);
  useEffect(() => {
    if (scene && refit > 0) scene.fitToStage();
  }, [scene, refit]);
  useEffect(() => {
    if (!scene || command == null) return;
    if (command.kind === "reset") scene.resetView();
    else if (command.target != null) scene.focus(command.target);
  }, [scene, command]);
  useCameraMemory(scene, remember, s.at, { refit, command });

  const body = tip ? hoverBody(s.graph, tip.h, t, s.sources) : null;

  const keyNodes = useMemo(() => classCards(s.graph), [s.graph]);
  const onCanvasKey = (e: KeyboardEvent<HTMLCanvasElement>) => {
    const next = stepNode(keyNodes, tip?.h.id ?? null, e.key);
    if (next !== null) {
      e.preventDefault();
      if (!scene) return;
      // A turning view stands still for the card, as it does for the pointer.
      s.setRotate(false);
      let at = scene.standsAt(next);
      const { clientWidth: w, clientHeight: h } = e.currentTarget;
      if (at === null) return;
      if (at.x < 0 || at.y < 0 || at.x > w || at.y > h) {
        scene.focus(next);
        at = { x: w / 2, y: h / 2 };
      }
      showTip({ h: { kind: "node", id: next }, ...at, width: w, height: h });
    } else if (e.key === "Enter" && tip && tipEl) {
      e.preventDefault();
      tipEl.focus({ preventScroll: true });
    } else if (e.key === "Escape" && tip) {
      e.stopPropagation();
      showTip(null);
    }
  };
  const onTipKey = (e: KeyboardEvent<HTMLDivElement>) => {
    e.stopPropagation();
    if (e.key === "Escape") canvasRef.current?.focus({ preventScroll: true });
    if (e.key === "Escape" || tabLeaves(e, canvasRef.current)) showTip(null);
  };
  const onTipLeave = (e: MouseEvent<HTMLDivElement>) => {
    // Read from the keyboard, it stays until the focus leaves it.
    if (!e.currentTarget.contains(document.activeElement)) showTip(null);
  };
  const up = tip !== null && tip.y > tip.height / 2;
  const staying =
    tip !== null && keyNodes.includes(tip.h.id)
      ? {
          ref: setTipEl,
          left: tip.x > tip.width / 2,
          up,
          room: (up ? tip.y : tip.height - tip.y) - 2 * TIP_GAP,
          onMouseEnter: keepTip,
          onMouseLeave: onTipLeave,
          onKeyDown: onTipKey,
        }
      : undefined;

  return (
    <Stage3D
      wrapRef={wrapRef}
      canvasRef={canvasRef}
      labelsRef={labelsRef}
      ready={scene != null}
      error={error}
      canvasLabel={t("graph3d.canvasLabel")}
      tip={tip && body ? { x: tip.x, y: tip.y, body, stays: staying } : null}
      scene={scene}
      exportName={exportName}
      testId={testId}
      controls={controls}
      bare={bare}
      flat={s.flat}
      keys={
        keyNodes.length > 0
          ? {
              onKeyDown: onCanvasKey,
              onBlur: (e) => {
                if (tip && !tipEl?.contains(e.relatedTarget)) showTip(null);
              },
            }
          : undefined
      }
      legend={<GraphLegend graph={s.graph} />}
    />
  );
}

/** Each look the graph draws -- a shape for the kind, a colour for the variant -- and, where terms
 * carry a status, the four styles a term's name takes. */
export function GraphLegend({ graph }: { graph: GraphData }) {
  const { t } = useTranslation();
  const looks = new Map<string, { type: NodeType; name: string } & Look>();
  for (const type of LEGEND)
    for (const n of graph.nodes)
      if (n.type === type) {
        const look = nodeLook(n);
        // A plain look is named as its node is (kindKey: the Ontology View's tables are tables).
        const name = look.variant === "plain" ? kindKey(n) : `graph3d.look_${look.variant}`;
        looks.set(`${type}:${look.variant}`, { type, name, ...look });
      }
  const statuses = graph.nodes.some((n) => n.status !== undefined);
  return (
    <>
      {[...looks.entries()].map(([key, l]) => {
        // A solid seen as a polygon is clipped to its outline, which an export paints too.
        const outline = GLYPH_OUTLINE[l.shape];
        return (
          <span key={key} data-testid={`legend-${key}`}>
            <i
              className={`g3d-shape g3d-shape-${l.shape}`}
              data-glyph={outline ? glyphPoints(outline) : undefined}
              // A ring's colour is its border; every other shape is filled.
              style={
                l.shape === "torus"
                  ? { borderColor: lookColour(l.colour) }
                  : {
                      background: lookColour(l.colour),
                      ...(outline ? { clipPath: glyphClip(outline) } : {}),
                    }
              }
            />
            {l.type === "term" && l.variant in ROLE_MARK && (
              <b className="g3d-role-mark" data-testid={`legend-mark-${l.variant}`}>
                {ROLE_MARK[l.variant as keyof typeof ROLE_MARK]}
              </b>
            )}
            {t(l.name)}
          </span>
        );
      })}
      {graph.nodes.some((n) => n.grounding !== undefined) &&
        (["grounded", "grounded_pending"] as const).map((g) => (
          <span key={g} data-testid={`legend-grounding-${g}`}>
            <GroundIcon state={g} size={14} style={{ verticalAlign: "middle" }} />
            {t(`graph3d.grounding_${g}`)}
          </span>
        ))}
      {statuses &&
        (["approved", "draft", "deprecated", "retired"] as const).map((st) => (
          <span
            key={st}
            className={`g3d-legend-status ${labelClass(st)}`.trim()}
            data-testid={`legend-status-${st}`}
          >
            {t(`graph3d.status_${st}`)}
          </span>
        ))}
    </>
  );
}
