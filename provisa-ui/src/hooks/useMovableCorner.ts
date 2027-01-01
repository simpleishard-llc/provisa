// Copyright (c) 2026 Kenneth Stott
// Canary: e3e7e547-cd12-4c02-8589-bd95fa2bbc78
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: a floating button the reader drags to where it is out of the way, kept there per
// browser. Its place is measured from the window's bottom right, where it starts.

import {
  useRef,
  useState,
  useSyncExternalStore,
  type MouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useLocalStorage } from "../components/graph/graph-persistence";

/** Where the button stands, as its distance from the window's right and bottom edges (px). */
export interface Corner {
  right: number;
  bottom: number;
}

/** The least left between the button and any edge of the window. */
const EDGE = 8;
/** A press that moves less than this is a click. */
const DRAG_FROM = 4;

function onResize(changed: () => void): () => void {
  window.addEventListener("resize", changed);
  return () => window.removeEventListener("resize", changed);
}

export interface MovableCorner {
  /** Where to draw it: the kept place, brought inside the window as it is now. */
  corner: Corner;
  /** `onPointerDown` of the button. */
  startMove: (e: ReactPointerEvent) => void;
  /** `onClickCapture` of the button: the click that ends a drag is not one. */
  onClickCapture: (e: MouseEvent) => void;
}

/** `size` is the button's width and height; it starts at `initial`. */
export function useMovableCorner(
  storageKey: string,
  { initial, size }: { initial: Corner; size: number },
): MovableCorner {
  const [kept, setKept] = useLocalStorage<Corner>(storageKey, initial);
  const [dragged, setDragged] = useState<Corner | null>(null);
  const moved = useRef(false);
  const width = useSyncExternalStore(onResize, () => window.innerWidth);
  const height = useSyncExternalStore(onResize, () => window.innerHeight);

  const inside = (at: Corner): Corner => ({
    right: Math.max(EDGE, Math.min(width - size - EDGE, at.right)),
    bottom: Math.max(EDGE, Math.min(height - size - EDGE, at.bottom)),
  });
  const corner = inside(dragged ?? kept);

  const startMove = (e: ReactPointerEvent) => {
    moved.current = false;
    if (e.button !== 0) return;
    const from = { x: e.clientX, y: e.clientY };
    const at = (ev: PointerEvent) =>
      inside({
        right: corner.right - (ev.clientX - from.x),
        bottom: corner.bottom - (ev.clientY - from.y),
      });
    const onMove = (ev: PointerEvent) => {
      if (!moved.current && Math.hypot(ev.clientX - from.x, ev.clientY - from.y) < DRAG_FROM)
        return;
      moved.current = true;
      setDragged(at(ev));
    };
    const stop = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", stop);
      setDragged(null);
    };
    const onUp = (ev: PointerEvent) => {
      if (moved.current) setKept(at(ev));
      stop();
      // The click a drag ends with comes before any timer; a drag let go off the button has none.
      window.setTimeout(() => (moved.current = false));
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", stop);
  };

  const onClickCapture = (e: MouseEvent) => {
    if (!moved.current) return;
    moved.current = false;
    e.preventDefault();
    e.stopPropagation();
  };

  return { corner, startMove, onClickCapture };
}
