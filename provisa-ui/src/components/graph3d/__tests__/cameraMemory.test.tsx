// Copyright (c) 2026 Kenneth Stott
// Canary: 21baeb33-22ec-4215-bcfd-42efc7014d94
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a page's 3D graph comes back from where its reader left the camera.

import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as THREE from "three";
import type { CameraCommand } from "../../../pages/tables/profile3d/Stage3D";
import type { GraphData } from "../graphModel";
import type { GraphScene } from "../graphScene";
import { useCameraMemory } from "../useCameraMemory";

vi.mock("three", async (actual) => {
  const real = await actual<typeof import("three")>();
  class Renderer {
    shadowMap = { enabled: false, type: 0 };
    outputColorSpace = "";
    domElement = document.createElement("canvas");
    setPixelRatio() {}
    setSize() {}
    setClearColor() {}
    render() {}
    dispose() {}
  }
  return { ...real, WebGLRenderer: Renderer };
});

const THEME = {
  canvas: "#ffffff",
  ground: "#eeeeee",
  grid: "#cccccc",
  ramp: ["#000000", "#333333", "#666666", "#999999", "#cccccc"] as [
    string,
    string,
    string,
    string,
    string,
  ],
  wallA: "#eeeeee",
  wallB: "#dddddd",
  wallLine: "#bbbbbb",
  nul: "#999999",
  qTail: "#aa0000",
  qMid: "#aaaa00",
  hl: "#0000aa",
  accent: "#00aa00",
  warm: "#aa5500",
  cool: "#0055aa",
  family: {
    numeric: "#111111",
    temporal: "#222222",
    text: "#333333",
    boolean: "#444444",
    other: "#555555",
    foreign: "#666666",
  },
  dark: false,
};

const G: GraphData = {
  nodes: [
    { id: "term:1", type: "term", label: "Customer" },
    { id: "term:2", type: "term", label: "Party" },
  ],
  edges: [],
};
type Places = Map<string, [number, number, number]>;
const at = (x: number): Places =>
  new Map([
    ["term:1", [0, 0, 0]],
    ["term:2", [x, 0, 0]],
  ]);
const NOTHING = { refit: 0, command: null as CameraCommand | null };
const RESET: CameraCommand = { kind: "reset", target: null, seq: 1 };

type Inside = { camera: THREE.PerspectiveCamera; controls: { target: THREE.Vector3 } };
const where = (scene: GraphScene) => {
  const { camera, controls } = scene as unknown as Inside;
  return [...camera.position.toArray(), ...controls.target.toArray()].map((v) => +v.toFixed(6));
};

/** The page opened: its scene, and how it is left. */
async function open(places: Places, name: string | undefined = "ontology.3d", asked = NOTHING) {
  const { GraphScene } = await import("../graphScene");
  const canvas = document.createElement("canvas");
  document.createElement("div").appendChild(canvas);
  const scene = new GraphScene(
    canvas,
    document.createElement("div"),
    { onHover: () => {}, onSelect: () => {}, onUserMove: () => {} },
    THEME,
    (g) => g,
  );
  scene.setData(G, places, true);
  const opened = where(scene);
  const hook = renderHook((p) => useCameraMemory(scene, name, p.places, p.asked), {
    initialProps: { places, asked },
  });
  return {
    scene,
    opened,
    ask: (next: typeof NOTHING) => hook.rerender({ places, asked: next }),
    leave: () => {
      hook.unmount();
      scene.dispose();
    },
  };
}

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

describe("a page's 3D graph", () => {
  it("opens fitted, and comes back from where its reader left the camera", async () => {
    const first = await open(at(2));
    expect(where(first.scene)).toEqual(first.opened);
    first.scene.zoom(2);
    const left = where(first.scene);
    first.leave();
    const again = await open(at(2));
    expect(where(again.scene)).toEqual(left);
    expect(left).not.toEqual(again.opened);
    again.leave();
  });

  it("laid out otherwise, opens fitted", async () => {
    const first = await open(at(2));
    first.scene.zoom(2);
    first.leave();
    const other = await open(at(5));
    expect(where(other.scene)).toEqual(other.opened);
    other.leave();
  });

  it("after Reset view comes back fitted; a reset asked before it was shown is not asked again", async () => {
    const first = await open(at(2));
    first.scene.zoom(2);
    first.scene.resetView(true);
    first.ask({ ...NOTHING, command: RESET });
    first.leave();
    const again = await open(at(2), "ontology.3d", { ...NOTHING, command: RESET });
    expect(where(again.scene)).toEqual(again.opened);
    again.scene.zoom(2);
    const left = where(again.scene);
    again.leave();
    const third = await open(at(2), "ontology.3d", { ...NOTHING, command: RESET });
    expect(where(third.scene)).toEqual(left);
    third.leave();
  });

  it("with no name keeps nothing", async () => {
    const hook = await open(at(2));
    hook.leave();
    expect(Object.keys(localStorage).filter((k) => k.includes("graph.view."))).toEqual([]);
  });
});
