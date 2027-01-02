// Copyright (c) 2026 Kenneth Stott
// Canary: 69948cf3-cc52-4000-a2c9-7357925f8d81
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a page's 3D graph comes back from where its reader left the camera. With none kept it
// opens as the scene does, fitted whole.

import { useCallback, useEffect, useRef } from "react";
import { rememberedView, VIEW_SAVE_MS } from "../../lib/rememberedView";
import { stableHash } from "../../lib/stableHash";
import type { CameraView } from "../../pages/tables/profile3d/baseScene";
import type { CameraCommand } from "../../pages/tables/profile3d/Stage3D";
import type { GraphScene } from "./graphScene";

type Places = Map<string, [number, number, number]>;

/** What is drawn, as a number: each node where it stands. */
const drawingOf = (at: Places) =>
  stableHash([...at].map(([id, p]) => `${id}\u0001${p.map((v) => v.toFixed(2))}`).join("\u0002"));

/** Keeps the camera of the graph laid out ``at`` as ``name`` (nothing, with no name). A fit or
 * a reset in ``asked`` forgets the view. Called after the effects that draw the scene, so what it
 * restores is not fitted over. */
export function useCameraMemory(
  scene: GraphScene | null,
  name: string | undefined,
  at: Places,
  asked: { refit: number; command: CameraCommand | null },
): void {
  const places = useRef(at);
  useEffect(() => {
    places.current = at;
  });
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const stop = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }, []);
  useEffect(() => {
    if (!scene || name === undefined) return;
    const store = rememberedView<CameraView>(name);
    const save = () => {
      stop();
      const view = scene.readerView();
      if (view !== null) store.write(drawingOf(places.current), view);
    };
    scene.watchView(() => {
      stop();
      timer.current = setTimeout(save, VIEW_SAVE_MS);
    });
    return () => {
      scene.watchView(null);
      if (timer.current !== null) save();
    };
  }, [scene, name, stop]);
  // What was asked last: a fit or a reset asked before this stage was shown is not asked again.
  const last = useRef(asked);
  const { refit, command } = asked;
  useEffect(() => {
    const was = last.current;
    last.current = { refit, command };
    if (name === undefined) return;
    if (refit === was.refit && (command === was.command || command?.kind !== "reset")) return;
    stop();
    rememberedView(name).forget();
  }, [name, refit, command, stop]);
  useEffect(() => {
    if (!scene || name === undefined || scene.readerView() !== null) return;
    const kept = rememberedView<CameraView>(name).read(drawingOf(at));
    if (kept !== null) scene.showView(kept);
  }, [scene, name, at]);
}
