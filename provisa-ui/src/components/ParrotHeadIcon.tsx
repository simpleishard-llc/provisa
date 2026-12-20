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
  "M9 6.5a7 7 0 0 1 12 5c0 4-2 7.5-5 10.5",
  // Upper mandible, curving down to the hook.
  "M9 6.5C5 6.5 2.5 9.5 2.5 13.2c0 1.3.5 2.4 1.5 3",
  // Underside of the hook, back to the corner of the mouth.
  "M4 16.2c.4-2.2 2.4-3.7 5.5-3.7",
  // Throat.
  "M9.5 12.5c-.3 4 .7 7 2.5 9.5",
  // Eye.
  "M14 9.5h.01",
  // Crest feather.
  "M15.5 3.5c.6-1.2 1.8-2 3.2-2",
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
