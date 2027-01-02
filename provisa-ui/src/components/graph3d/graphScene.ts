// Copyright (c) 2026 Kenneth Stott
// Canary: 5e2d8b41-7c93-4a06-b1f8-2d9e6c4a7b53
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2128: the data product graph's scene — a shape per node type, a rod per edge coloured by its
// kind, an arrowhead on each directed edge (DIRECTED). Imported only through a dynamic import(), so
// three.js loads when the graph is first shown.

import * as THREE from "three";
import {
  BaseScene,
  type SceneCallbacks,
  type SceneTheme,
  type VectorScene,
} from "../../pages/tables/profile3d/baseScene";
import type { GroundingEdge } from "../../api/glossary";
import { labelFit, loosen, type ViewNode } from "../../pages/tables/profile3d/bestView";
import { edgeClass } from "./layeredLayout";
import { hiddenLabels, labelPx, LABEL_FONT_PX } from "./labelSize";
import type { EdgeKind, GraphData, GraphEdge, GraphNode, NodeType } from "./graphModel";
import { ROLE_MARK, groundClass, labelClass, lookColour, nodeLook, type Shape } from "./nodeLook";

export type GraphHover = { kind: "node"; id: string } | { kind: "edge"; id: string };

interface NodeMesh {
  node: GraphNode;
  mesh: THREE.Mesh;
  radius: number;
  label: HTMLDivElement;
}

interface EdgeMesh {
  edge: GraphEdge;
  meshes: THREE.Mesh[];
  /** The line's name (NAMED), pinned to the point ``at`` gives from the nodes as they are now. */
  label: { el: HTMLDivElement; at: () => THREE.Vector3 } | null;
}

const UP = new THREE.Vector3(0, 1, 0);

/** Whether a pick of ``focus`` lights ``edge`` in 3D: every edge of the picked node, whatever its
 * type (rank, association, binding); the rest are faded. */
export function pickLights(edge: GraphEdge, focus: string): boolean {
  return edge.a === focus || edge.b === focus;
}

/** The materials edges are drawn with, each with a faded copy for the edges away from a pick. */
const EDGE_MATERIALS = [
  "structure",
  "link",
  "quality",
  "tagged",
  "meaning",
  "relationship",
  "outside",
  "lineage",
] as const;

/** The edges that run one way, drawn with an arrowhead at the end they point to: lineage
 * downstream, a term edge from its subject (Customer KIND_OF Party), a check and a profile to the
 * table they read. Membership and containment have no direction worth drawing. */
const DIRECTED: ReadonlySet<EdgeKind> = new Set([
  "lineage",
  "column_lineage",
  "term_edge",
  "checks",
  "profiled",
]);

/** REQ-2174 (amended 2026-11-07): a term link is dashed, told apart from a table's relationship by
 * more than colour; each of them is named on the link, the term link by its type and the
 * relationship by its name. */
const DASHED: ReadonlySet<EdgeKind> = new Set(["term_edge"]);
const NAMED: ReadonlySet<EdgeKind> = new Set(["term_edge", "relationship"]);
/** A dash's length, and the gap after it, in layout units. */
const DASH = 0.35;

/** The control point of the arc a layered layout draws a lateral edge on, from ``a`` to ``b``: it
 * bulges sideways in the layout's plane, clear of the straight rods. */
function arcControl(a: THREE.Vector3, b: THREE.Vector3): THREE.Vector3 {
  const unit = b.clone().sub(a).normalize();
  const side = new THREE.Vector3(-unit.y, unit.x, 0);
  return a
    .clone()
    .add(b)
    .multiplyScalar(0.5)
    .add(side.multiplyScalar(a.distanceTo(b) * 0.3));
}

/** Whose label stays when two collide: the lower rank. A line's name ranks after every node's
 * name, a line of the selected or hovered node (or the hovered line) ahead of the other lines. */
const LABEL_RANK: Record<NodeType, number> = {
  product: 0,
  domain: 1,
  table: 2,
  term: 3,
  command: 4,
  checker: 5,
  relation: 6,
  tag: 7,
  profile: 8,
  column: 9,
};
const EDGE_LABEL_RANK_FOCUSED = 10;
const EDGE_LABEL_RANK = 11;

/** REQ-2141: how far from its term a grounding's name stands on its line. At the middle a column's
 * own name, drawn beside a short line, is over it. */
const GROUNDING_NAME_AT = 0.28;

/** A character's width in a label at its resting size: the label font is monospace, a character
 * 0.6 of the size. */
const LABEL_CHAR_PX = LABEL_FONT_PX * 0.6;

const SIZE: Record<NodeType, number> = {
  product: 0.75,
  domain: 0.95,
  table: 0.45,
  column: 0.2,
  command: 0.38,
  checker: 0.36,
  profile: 0.32,
  tag: 0.28,
  term: 0.36,
  relation: 0.36,
};

function geometry(shape: Shape, r: number): THREE.BufferGeometry {
  switch (shape) {
    case "icosahedron":
      return new THREE.IcosahedronGeometry(r, 0);
    case "sphere":
      // A domain was sized as a thin ring; solid, it sits at about the size of the other nodes.
      return new THREE.SphereGeometry(r * 0.55, 20, 14);
    case "box":
      return new THREE.BoxGeometry(r * 1.6, r * 1.1, r * 1.1);
    case "cube":
      return new THREE.BoxGeometry(r * 1.3, r * 1.3, r * 1.3);
    case "cone":
      return new THREE.ConeGeometry(r, r * 1.8, 16);
    case "tetrahedron":
      return new THREE.TetrahedronGeometry(r * 1.3, 0);
    case "cylinder":
      return new THREE.CylinderGeometry(r, r, r * 1.4, 16);
    case "dodecahedron":
      return new THREE.DodecahedronGeometry(r, 0);
    case "diamond":
      return new THREE.OctahedronGeometry(r * 1.2, 0);
    case "torus":
      return new THREE.TorusGeometry(r * 0.75, r * 0.3, 10, 24);
  }
}

export class GraphScene extends BaseScene<GraphHover> {
  private world: THREE.Group | null = null;
  private nodes: NodeMesh[] = [];
  private edgeMeshes: EdgeMesh[] = [];
  private arcs = false;
  private mats: Record<string, THREE.Material> = {};
  /** Each edge material dimmed, for the edges away from what is picked: the same hue, less light. */
  private faded: Record<string, THREE.Material> = {};
  private graph: GraphData = { nodes: [], edges: [] };
  private at = new Map<string, [number, number, number]>();
  private selected: string | null = null;
  private hover: GraphHover | null = null;
  private halo: THREE.Mesh | null = null;
  private extentX = 8;
  private extentY = 8;
  /** The farthest node from the centre. */
  private reach = 8;
  /** REQ-2174: nodes drawn at this share of full size, set against the best view. Labels are
   * not: they keep a readable size that follows the zoom (labelPx). */
  private sized = 1;
  /** The labels' font size last set, in px. */
  private labelSize = 0;
  /** How far the 3D camera stood from its target at the resting view (resetView): labels are at
   * their resting size there. */
  private restDistance = 0;
  /** REQ-2141: a grounding edge's name, in the reader's language. */
  private readonly groundingName: (grounding: GroundingEdge) => string;

  constructor(
    canvas: HTMLCanvasElement,
    labelsEl: HTMLElement,
    callbacks: SceneCallbacks<GraphHover>,
    theme: SceneTheme,
    groundingName: (grounding: GroundingEdge) => string,
  ) {
    super(canvas, labelsEl, callbacks, theme);
    this.groundingName = groundingName;
    this.buildMaterials();
  }

  /** The name drawn on the line ``e``: a term link's type, a relationship's name, or what a
   * grounding is to its term; none for any other line. */
  private nameOf(e: GraphEdge): string | undefined {
    if (e.grounding) return this.groundingName(e.grounding);
    return NAMED.has(e.kind) ? e.label : undefined;
  }

  // ---------- public ----------

  setData(graph: GraphData, at: Map<string, [number, number, number]>, resetCamera: boolean) {
    this.invalidate();
    this.graph = graph;
    this.at = at;
    this.sized = 1;
    this.rebuild();
    this.fitLabels();
    if (resetCamera) this.resetView(true);
  }

  /** Nodes, edges and arrowheads, flat (an SVG export). */
  get canVector(): boolean {
    return true;
  }

  vector(): VectorScene {
    return this.vectorOf([
      ...this.edgeMeshes.flatMap((e) => e.meshes),
      ...this.nodes.map((n) => n.mesh),
    ]);
  }

  setSelected(id: string | null) {
    this.invalidate();
    this.selected = id;
    this.paint();
  }

  /** Where node ``id`` stands on the stage, in px; null when it is not drawn. */
  standsAt(id: string): { x: number; y: number } | null {
    const mesh = this.nodes.find((n) => n.node.id === id)?.mesh;
    if (!mesh) return null;
    const p = mesh.position.clone().project(this.camera);
    const { clientWidth: w, clientHeight: h } = this.canvas;
    return { x: ((p.x + 1) / 2) * w, y: ((1 - p.y) / 2) * h };
  }

  setHover(h: GraphHover | null) {
    this.invalidate();
    if (h?.kind === this.hover?.kind && h?.id === this.hover?.id) return;
    this.hover = h;
    this.paint();
  }

  /** REQ-2174: the best view, from the distance that fits the whole layout; in 2D, face-on with
   * the orthographic camera fitted to the layout. */
  resetView(instant = false) {
    this.invalidate();
    const view = this.best ?? this.settleView();
    if (!view) throw new Error("a graph scene always has a view");
    const centre = new THREE.Vector3(0, 0, 0);
    if (this.flat) {
      this.orthoHalf = this.flatFit();
      this.ortho.zoom = 1;
      this.fitOrtho();
    }
    this.flyTo(view.dir.clone().multiplyScalar(this.fitDistance()), centre, instant, view.up);
    // Where the camera comes to rest: the orbit controls hold it within their farthest distance.
    this.restDistance = Math.min(this.fitDistance(), this.controls.maxDistance);
  }

  focus(id: string) {
    this.invalidate();
    const n = this.nodes.find((x) => x.node.id === id);
    const view = this.best;
    if (!n || !view) return;
    const tgt = n.mesh.position.clone();
    this.flyTo(tgt.clone().add(view.dir.clone().multiplyScalar(8)), tgt, false, view.up);
  }

  /** REQ-2174: in a layered layout the lateral edges are arcs laid over the rank and flow edges. */
  setArcs(on: boolean) {
    this.arcs = on;
    // A layered layout is flat (z = 0): the 3D view faces it, as the 2D one does.
    this.planar = on;
  }

  setFlat(on: boolean) {
    super.setFlat(on);
    this.settleView();
  }

  // ---------- best view (REQ-2174) ----------

  protected viewContent(): { nodes: ViewNode[]; edges: [number, number][] } {
    const perUnit = this.pxPerUnit();
    const index = new Map(this.nodes.map((n, i) => [n.node.id, i]));
    return {
      nodes: this.nodes.map((n) => ({
        at: n.mesh.position.clone(),
        radius: n.radius,
        label: (n.node.label.length * LABEL_CHAR_PX) / perUnit,
      })),
      edges: this.graph.edges.flatMap((e) => {
        const a = index.get(e.a);
        const b = index.get(e.b);
        return a === undefined || b === undefined ? [] : [[a, b] as [number, number]];
      }),
    };
  }

  /** How far back the 3D camera stands: far enough that a sphere round the whole layout, and a
   * margin, fits the narrower of the field of view's two angles. In 2D the distance only keeps
   * the content in front of the camera. */
  private fitDistance(): number {
    const half = THREE.MathUtils.degToRad(this.persp.fov / 2);
    // Facing a planar layout, far enough that its bounds and a margin fill the frame, as 2D's fit.
    if (this.planar && !this.flat)
      return Math.max(
        (this.extentY + 2) / Math.tan(half),
        (this.extentX + 2) / (Math.tan(half) * Math.max(this.aspect, 0.5)),
      );
    const across = Math.atan(Math.tan(half) * Math.max(this.aspect, 0.5));
    return (this.reach + 2) / Math.sin(Math.min(half, across));
  }

  /** Half the 2D camera's height that fits the flat layout and a margin. */
  private flatFit(): number {
    return Math.max(this.extentY + 2, (this.extentX + 2) / Math.max(this.aspect, 0.5));
  }

  /** CSS pixels per world unit at the content, from the resting view's distance. */
  private pxPerUnit(): number {
    const height = (this.canvas.parentElement as HTMLElement).clientHeight;
    const across = this.flat
      ? 2 * this.flatFit()
      : 2 * this.fitDistance() * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2));
    return Math.max(1, height) / across;
  }

  /** Nodes sized so the smallest gap at the best view holds a label. In 2D the pairs sizing
   * cannot part are moved apart in the view's plane, and the graph is drawn again from there; in
   * 3D the layout is left as it is (moving pairs in the view's plane flattens it), and a label
   * still colliding is hidden (onLabelsPlaced). */
  private fitLabels() {
    const view = this.settleView();
    if (!view) return;
    const content = this.viewContent();
    const { scale, crowded } = labelFit(content.nodes, view.dir, view.up);
    this.sized = scale;
    if (this.flat && crowded.length > 0) {
      const moved = loosen(content.nodes, crowded, view.dir, view.up, scale);
      this.at = new Map(this.nodes.map((n, i) => [n.node.id, moved[i].toArray()]));
    }
    this.rebuild();
  }

  // ---------- BaseScene ----------

  /** How near the camera is, against the resting view: 1 there, 2 at half the distance (in 2D,
   * the orthographic camera's zoom). */
  private zoomNow(): number {
    if (this.flat) return this.ortho.zoom;
    // Before the first resting view, and with the camera on its target, the resting size.
    const d = this.camera.position.distanceTo(this.controls.target);
    return this.restDistance > 0 && d > 0 ? this.restDistance / d : 1;
  }

  /** Labels at a readable size that follows the zoom (labelPx), never shrunk to fit; no two drawn
   * over each other: a label colliding with one ranked ahead of it is hidden (its node's full
   * name is in the hover card). The selected and hovered nodes rank first, then the node types
   * the graph is about, nearest the camera first. */
  protected onLabelsPlaced() {
    const px = labelPx(this.zoomNow());
    if (px !== this.labelSize) {
      this.labelSize = px;
      for (const n of this.nodes) n.label.style.fontSize = `${px}px`;
    }
    const lead = (n: NodeMesh) =>
      n.node.id === this.selected || (this.hover?.kind === "node" && this.hover.id === n.node.id)
        ? -1
        : LABEL_RANK[n.node.type];
    const focus = this.hover?.kind === "node" ? this.hover.id : this.selected;
    const edgeLead = (e: GraphEdge) =>
      (this.hover?.kind === "edge" && this.hover.id === e.id) ||
      (focus != null && (e.a === focus || e.b === focus))
        ? EDGE_LABEL_RANK_FOCUSED
        : EDGE_LABEL_RANK;
    const cam = this.camera.position;
    const ranked = [
      ...this.nodes.map((n) => ({
        el: n.label,
        rank: lead(n),
        d: n.mesh.position.distanceTo(cam),
      })),
      ...this.edgeMeshes.flatMap((em) =>
        em.label
          ? [{ el: em.label.el, rank: edgeLead(em.edge), d: em.label.at().distanceTo(cam) }]
          : [],
      ),
    ]
      .filter((l) => l.el.style.visibility !== "hidden")
      .sort((a, b) => a.rank - b.rank || a.d - b.d);
    const hidden = hiddenLabels(ranked.map(({ el }) => el.getBoundingClientRect()));
    ranked.forEach(({ el }, i) => {
      if (hidden[i]) el.style.visibility = "hidden";
    });
  }

  protected applyTheme() {
    this.buildMaterials();
    this.rebuild();
  }

  protected disposeContent() {
    this.clearWorld();
    Object.values(this.mats).forEach((m) => m.dispose());
    Object.values(this.faded).forEach((m) => m.dispose());
  }

  protected pickHit(ray: THREE.Raycaster): GraphHover | null {
    const targets: THREE.Object3D[] = [];
    for (const n of this.nodes) targets.push(n.mesh);
    for (const e of this.edgeMeshes) targets.push(...e.meshes);
    const hit = ray.intersectObjects(targets, false)[0];
    if (!hit) return null;
    const ud = hit.object.userData as { node?: string; edge?: string };
    if (ud.node != null) return { kind: "node", id: ud.node };
    if (ud.edge != null) return { kind: "edge", id: ud.edge };
    return null;
  }

  // ---------- building ----------

  private buildMaterials() {
    Object.values(this.mats).forEach((m) => m.dispose());
    Object.values(this.faded).forEach((m) => m.dispose());
    const th = this.theme;
    // Lit by their own colour too: an edge is a thin rod, and the sun alone leaves most of it dark.
    const rod = (color: string, opacity = 0.95) =>
      new THREE.MeshStandardMaterial({
        color,
        emissive: color,
        emissiveIntensity: th.dark ? 0.55 : 0.25,
        roughness: 0.6,
        transparent: true,
        opacity,
      });
    this.mats = {
      structure: rod(th.family.other, 0.8),
      link: rod(th.accent),
      quality: rod(th.qTail),
      tagged: rod(th.family.boolean, 0.8),
      meaning: rod(th.cool),
      relationship: rod(th.family.text),
      outside: rod(th.family.foreign, 0.8),
      lineage: rod(th.hl),
      halo: new THREE.MeshBasicMaterial({
        color: th.accent,
        transparent: true,
        opacity: 0.16,
        depthWrite: false,
      }),
      grid: new THREE.LineBasicMaterial({ color: th.grid, transparent: true, opacity: 0.9 }),
    };
    this.faded = {};
    for (const key of EDGE_MATERIALS) {
      const lit = this.mats[key] as THREE.MeshStandardMaterial;
      const dim = lit.clone();
      dim.emissiveIntensity = lit.emissiveIntensity * 0.45;
      dim.opacity = lit.opacity * 0.6;
      this.faded[key] = dim;
    }
  }

  /** A node's material: solid and opaque, with a little light of its own so a shape's faces
   * turned from the sun still read on the canvas. */
  private solid(color: string): THREE.Material {
    return new THREE.MeshStandardMaterial({
      color,
      emissive: color,
      emissiveIntensity: this.theme.dark ? 0.5 : 0.3,
      roughness: 0.5,
      metalness: 0.05,
    });
  }

  /** A node's solid, opaque material in its look's colour (nodeLook): shared by every node of it. */
  private nodeMaterial(node: GraphNode): THREE.Material {
    const { colour } = nodeLook(node);
    const key = `look:${colour}`;
    let m = this.mats[key];
    if (!m) {
      m = this.solid(lookColour(colour));
      this.mats[key] = m;
    }
    return m;
  }

  /** ``kind``'s material; ``faded`` for an edge away from what is picked (same hue, dimmer). */
  private edgeMaterial(kind: EdgeKind, faded = false): THREE.Material {
    const key = this.edgeMaterialKey(kind);
    return (faded ? this.faded : this.mats)[key];
  }

  private edgeMaterialKey(kind: EdgeKind): string {
    switch (kind) {
      case "in_domain":
      case "member":
      case "has_column":
      case "command":
      case "owns":
        return "structure";
      case "product_link":
        return "link";
      case "checks":
      case "profiled":
        return "quality";
      case "tagged":
        return "tagged";
      case "term_edge":
      case "term_binding":
        return "meaning";
      case "relationship":
        return "relationship";
      case "relationship_outside":
        return "outside";
      case "lineage":
      case "column_lineage":
        return "lineage";
    }
  }

  private clearWorld() {
    if (this.world) {
      this.disposeTree(this.world);
      this.scene.remove(this.world);
    }
    this.clearPins();
    this.nodes = [];
    this.edgeMeshes = [];
    this.halo = null;
  }

  private rebuild() {
    this.clearWorld();
    const world = new THREE.Group();
    this.world = world;
    this.scene.add(world);
    const pos = new Map<string, THREE.Vector3>();
    let minY = 0;
    let extent = 1;
    let extentX = 1;
    let extentY = 1;
    let reach = 1;
    for (const node of this.graph.nodes) {
      const xyz = this.at.get(node.id);
      if (!xyz) continue;
      const p = new THREE.Vector3(...xyz);
      pos.set(node.id, p);
      minY = Math.min(minY, p.y);
      extent = Math.max(extent, Math.abs(p.x), Math.abs(p.y), Math.abs(p.z));
      extentX = Math.max(extentX, Math.abs(p.x));
      extentY = Math.max(extentY, Math.abs(p.y));
      reach = Math.max(reach, p.length());
      const r = SIZE[node.type];
      const mesh = new THREE.Mesh(geometry(nodeLook(node).shape, r), this.nodeMaterial(node));
      mesh.position.copy(p);
      mesh.scale.setScalar(this.sized);
      mesh.castShadow = true;
      mesh.userData.node = node.id;
      world.add(mesh);
      // REQ-2130: a proposal says why beside its name; a deprecated term's name is dimmed too.
      const label = this.pin(
        node.label,
        [
          "p3d-label p3d-node-label",
          `g3d-label-${node.type}`,
          labelClass(node.status),
          groundClass(node.grounding),
          node.unlinkedTables ? "g3d-label-unlinked" : "",
          // REQ-2281 (amended 2026-12-03): a term's entity badge, by its block's kind.
          node.entity ? `g3d-label-entity g3d-label-entity-${node.entity}` : "",
        ]
          .filter(Boolean)
          .join(" "),
        // Above its node on screen, whichever way the view stands.
        () =>
          mesh.position.clone().add(this.camera.up.clone().multiplyScalar(r * this.sized + 0.3)),
      );
      if (node.type === "term" && node.role) {
        // REQ-2141: its role, marked on its name: every term is one shape.
        const mark = document.createElement("span");
        mark.className = "g3d-role-mark";
        mark.style.color = lookColour(nodeLook(node).colour);
        mark.textContent = ROLE_MARK[node.role];
        label.prepend(mark);
      }
      label.style.fontSize = `${labelPx(this.zoomNow())}px`;
      this.nodes.push({ node, mesh, radius: r, label });
    }
    this.extentX = extentX;
    this.extentY = extentY;
    this.reach = reach;
    const nodeOf = new Map(this.nodes.map((n) => [n.node.id, n]));
    // The named lines between each pair of nodes, in drawing order: their names share a midpoint,
    // so the k-th of n is named (k+1)/(n+1) of the way along its own line.
    const pairKey = (e: GraphEdge) => [e.a, e.b].sort().join("\u0000");
    const named = new Map<string, string[]>();
    for (const e of this.graph.edges) {
      if (!this.nameOf(e) || !pos.has(e.a) || !pos.has(e.b)) continue;
      const k = pairKey(e);
      named.set(k, [...(named.get(k) ?? []), e.id]);
    }
    const HEAD = 0.4; // an arrowhead's length
    for (const e of this.graph.edges) {
      const a = pos.get(e.a);
      const b = pos.get(e.b);
      if (!a || !b) continue;
      const dir = b.clone().sub(a);
      const len = dir.length();
      const unit = dir.clone().normalize();
      const thick = 0.045 + 0.02 * Math.min(4, (e.paths ?? 1) - 1);
      const mat = this.edgeMaterial(e.kind);
      // A directed edge ends at its arrowhead's base, the head's tip on the target's surface (its
      // radius at its drawn scale), so no line shows past the tip; any other edge runs centre to
      // centre, inside both nodes.
      const target = nodeOf.get(e.b);
      if (!target) throw new Error(`edge ${e.id} ends at ${e.b}, which is not drawn`);
      const surface = target.radius * target.mesh.scale.x;
      const directed = DIRECTED.has(e.kind);
      const meshes: THREE.Mesh[] = [];
      // The unit direction the edge arrives along: the chord, or an arc's end tangent.
      let arrive = unit;
      let curve: THREE.QuadraticBezierCurve3 | null = null;
      const arced = this.arcs && edgeClass(e) === "lateral";
      if (arced) {
        // A quadratic arc bulging sideways in the layout's plane, clear of the straight rods.
        const ctrl = arcControl(a, b);
        curve = new THREE.QuadraticBezierCurve3(a.clone(), ctrl, b.clone());
        arrive = b.clone().sub(ctrl).normalize();
      }
      const rodLen = directed ? Math.max(0.01, len - surface - HEAD) : len;
      if (DASHED.has(e.kind)) {
        // Dashes along the arc, or along the rod's run: an odd count, so both ends are dashes.
        const along = (t: number) =>
          curve ? curve.getPoint(t) : a.clone().add(unit.clone().multiplyScalar(rodLen * t));
        const k = Math.max(3, Math.round((curve ? curve.getLength() : rodLen) / DASH));
        const n = k % 2 === 0 ? k + 1 : k;
        for (let i = 0; i < n; i += 2) {
          const p = along(i / n);
          const q = along((i + 1) / n);
          const d = q.clone().sub(p);
          const dash = new THREE.Mesh(
            new THREE.CylinderGeometry(thick, thick, d.length(), 6, 1, true),
            mat,
          );
          dash.position.copy(p.clone().add(q).multiplyScalar(0.5));
          dash.quaternion.setFromUnitVectors(UP, d.normalize());
          dash.userData.edge = e.id;
          world.add(dash);
          meshes.push(dash);
        }
      } else if (curve) {
        const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, 24, thick, 6, false), mat);
        tube.userData.edge = e.id;
        world.add(tube);
        meshes.push(tube);
      } else {
        const rodMesh = new THREE.Mesh(
          new THREE.CylinderGeometry(thick, thick, rodLen, 6, 1, true),
          mat,
        );
        rodMesh.position.copy(a.clone().add(unit.clone().multiplyScalar(rodLen / 2)));
        rodMesh.quaternion.setFromUnitVectors(UP, unit);
        rodMesh.userData.edge = e.id;
        world.add(rodMesh);
        meshes.push(rodMesh);
      }
      if (directed) {
        const cone = new THREE.Mesh(new THREE.ConeGeometry(thick * 3 + 0.06, HEAD, 10), mat);
        cone.position.copy(b.clone().sub(arrive.clone().multiplyScalar(surface + HEAD / 2)));
        cone.quaternion.setFromUnitVectors(UP, arrive);
        cone.userData.edge = e.id;
        world.add(cone);
        meshes.push(cone);
      }
      let label: EdgeMesh["label"] = null;
      const name = this.nameOf(e);
      if (name) {
        // On the line as its ends stand when the label is placed: the arc, or the straight run.
        const share = named.get(pairKey(e)) ?? [e.id];
        // Measured from the pair's first end, whichever way each line runs, so no two coincide.
        const k = (share.indexOf(e.id) + 1) / (share.length + 1);
        const along = e.a <= e.b ? k : 1 - k;
        const t = e.grounding && share.length === 1 ? GROUNDING_NAME_AT : along;
        const from = nodeOf.get(e.a)?.mesh;
        if (!from) throw new Error(`edge ${e.id} starts at ${e.a}, which is not drawn`);
        const to = target.mesh;
        const at = () => {
          const p = from.position;
          const q = to.position;
          return arced
            ? new THREE.QuadraticBezierCurve3(p.clone(), arcControl(p, q), q.clone()).getPoint(t)
            : p.clone().lerp(q, t);
        };
        const el = this.pin(name, `p3d-label g3d-edge-label g3d-edge-label-${e.kind}`, at);
        label = { el, at };
      }
      this.edgeMeshes.push({ edge: e, meshes, label });
    }
    const size = Math.ceil(extent * 2.4);
    this.layFloor(world, size, minY - 1.5, this.mats.grid as THREE.LineBasicMaterial);
    this.fitShadow(extent + 4);
    this.alignFloor();
    this.paint();
  }

  /** Light what is hovered or selected and fade the edges that do not touch it. */
  private paint() {
    const focus =
      this.hover?.kind === "node"
        ? this.hover.id
        : this.hover?.kind === "edge"
          ? null
          : this.selected;
    const edgeFocus = this.hover?.kind === "edge" ? this.hover.id : null;
    for (const em of this.edgeMeshes) {
      const touches =
        edgeFocus != null ? em.edge.id === edgeFocus : focus == null || pickLights(em.edge, focus);
      // One hue whether picked or not: the picked node's edges thicker and full bright, the rest
      // thinner and dimmer but plainly there; with nothing picked, every edge as drawn.
      const picked = edgeFocus != null || focus != null;
      const width = !picked ? 1 : touches ? 1.4 : 0.6;
      for (const m of em.meshes) {
        m.material = this.edgeMaterial(em.edge.kind, !touches);
        m.scale.set(width, 1, width);
      }
    }
    for (const n of this.nodes) {
      n.label.classList.toggle("is-selected", n.node.id === this.selected);
      n.label.classList.toggle(
        "is-hovered",
        this.hover?.kind === "node" && n.node.id === this.hover.id,
      );
    }
    if (this.halo) {
      this.halo.removeFromParent();
      this.halo.geometry.dispose();
      this.halo = null;
    }
    const sel = this.nodes.find((n) => n.node.id === this.selected);
    if (sel && this.world) {
      this.halo = new THREE.Mesh(
        new THREE.SphereGeometry(sel.radius * 1.35, 24, 16),
        this.mats.halo,
      );
      this.halo.position.copy(sel.mesh.position);
      this.world.add(this.halo);
    }
  }
}
