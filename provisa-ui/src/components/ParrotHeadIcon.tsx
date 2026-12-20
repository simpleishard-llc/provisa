// Copyright (c) 2026 Kenneth Stott
// Canary: 8d41c2e7-5b9a-4f36-a0e1-7c3b9d26f4a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19, POLLY ROWS AND HEAD): Polly's avatar is a parrot head drawn as an
// icon, the way a lucide icon is: a 24 grid, a 2px stroke, round caps and joins, the colour of the
// text around it, so it reads at avatar size in light and dark themes. Facing left: crown and crest,
// a hooked beak, the eye, and the neck.

import type { SVGProps } from "react";

const PATHS = [
  // Crown, over the back of the head and down the nape.
  "M8.5 8.3a6.5 6.5 0 0 1 12 2.7c0 4-2 7.5-5 10",
  // Upper mandible, curving down to the hook.
  "M8.5 8.3C5.5 8.5 4 10.8 4 13.5c0 1.2.6 2.3 1.6 2.8",
  // Underside of the hook, back to the lower mandible.
  "M5.6 16.3c-.1-1.9 1.3-3.3 3.4-3.3",
  // Lower mandible and throat.
  "M9 13c0 3.5 2 6 4 8",
  // Eye.
  "M12.5 10h.01",
  // Crest feather.
  "M15 4c.6-1.3 1.8-2 3.2-2",
];

type Props = Omit<SVGProps<SVGSVGElement>, "stroke" | "viewBox"> & { size?: number };

export function ParrotHeadIcon({ size = 16, ...rest }: Props) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      data-icon="parrot-head"
      {...rest}
    >
      {PATHS.map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}
