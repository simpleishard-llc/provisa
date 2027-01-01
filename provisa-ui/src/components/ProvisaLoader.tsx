// Copyright (c) 2026 Kenneth Stott
// Canary: 48237ed6-7082-41fc-a604-d49595387603
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Loader, px } from "@mantine/core";
import { useReducedMotion } from "@mantine/hooks";
import { forwardRef, type ComponentPropsWithoutRef, type CSSProperties } from "react";
import "./ProvisaLoader.css";

/**
 * REQ-1430 (amended 2026-12-26, A PROVISA SPINNER): the loading spinner drawn from the Provisa
 * mark (public/icon.svg): the stem and centre dot stand still while an arc runs round the bowl.
 * It takes Mantine's Loader root class, which carries --loader-size and --loader-color. Under
 * prefers-reduced-motion it pulses instead. SizedLoader draws it at medium size and larger.
 */
export const ProvisaLoader = forwardRef<HTMLSpanElement, ComponentPropsWithoutRef<"span">>(
  ({ className, ...others }, ref) => {
    const still = useReducedMotion();
    return (
      <span
        {...others}
        ref={ref}
        className={className ? `provisa-loader ${className}` : "provisa-loader"}
        data-provisa-loader=""
        data-motion={still ? "pulse" : "spin"}
      >
        {/* The mark's geometry, in its own units, centred in a square box. */}
        <svg
          viewBox="17 12.5 70 70"
          width="100%"
          height="100%"
          aria-hidden="true"
          focusable="false"
        >
          <rect className="pl-stem" x="30" y="18" width="15" height="64" rx="7" />
          <circle className="pl-track" cx="52" cy="35" r="16.25" />
          <circle className="pl-arc" cx="52" cy="35" r="16.25" pathLength="100" />
          <circle className="pl-dot" cx="52" cy="35" r="4.5" />
        </svg>
      </span>
    );
  },
);
ProvisaLoader.displayName = "ProvisaLoader";

/** Mantine's own default type. Its record is typed partial; the three built-in loaders are always in it. */
const StandardLoader = Loader.defaultLoaders.oval!;

/** Mantine's medium loader size (--loader-size-md), in px. */
const MEDIUM_PX = 36;

/**
 * Whether a Loader is drawn below medium size, read from what Mantine hands a loader type: the
 * --loader-size it set from the `size` prop, or none for a Loader given no size, which is medium.
 */
function isSmall(style: CSSProperties | undefined): boolean {
  const size = (style as Record<string, string | undefined> | undefined)?.["--loader-size"];
  if (size === undefined) return false;
  const named = /^var\(--loader-size-(\w+)\)$/.exec(size);
  if (named) return named[1] === "xs" || named[1] === "sm";
  const length = px(size);
  // A size worked out from the control around it: the loader inside a loading Button or ActionIcon,
  // which REQ-1430 (amended 2026-12-28) makes the standard one.
  if (typeof length === "string") return true;
  return length < MEDIUM_PX;
}

/**
 * REQ-1430 (amended 2026-12-28, SMALL SPINNERS ARE THE STANDARD ONE): the theme's Loader type.
 * Below medium size it is Mantine's standard loader; at medium size and larger, the Provisa one.
 */
export const SizedLoader = forwardRef<HTMLSpanElement, ComponentPropsWithoutRef<"span">>(
  (props, ref) => {
    const Drawn = isSmall(props.style) ? StandardLoader : ProvisaLoader;
    return <Drawn {...props} ref={ref} />;
  },
);
SizedLoader.displayName = "SizedLoader";
