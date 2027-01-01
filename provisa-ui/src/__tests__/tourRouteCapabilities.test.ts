// Copyright (c) 2026 Kenneth Stott
// Canary: 1486f697-ce6f-4581-bb90-0ea4622829b2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The guided tour is shown to whoever just created an org, and that person is an org_admin. A step
// whose route is gated on a right org_admin does not hold does not fail loudly: the route renders
// "You do not have permission to view this page", the step's anchor never mounts, and the runner
// sits on its waiting overlay until the anchor wait expires — a tour that stops dead partway with
// no error. /lineage was gated on `admin`, the PLATFORM wildcard (rights.py
// PLATFORM_BYPASS_CAPABILITIES), which no org role carries, while the endpoint behind it requires
// nothing at all.
//
// Both tables are plain literals, so they are read from the source rather than by mounting the
// router — what is asserted is the table itself, which is the thing that was wrong. The capability
// set is read from schema.sql's org_admin seed for the same reason: a right dropped from that seed
// has to surface here rather than in a tour nobody can finish.

import { describe, it, expect } from "vitest";
import { readFileSync } from "fs";
import { load } from "js-yaml";
import { resolve } from "path";
import { TOUR_STEPS, stepRoute, tourItinerary } from "../tour/tourSteps";

const SRC = resolve(__dirname, "..");
// REQ-2155: the standard roles' one definition.
const STANDARD_ROLES = resolve(SRC, "../../provisa/core/standard_roles.yaml");

function orgAdminCapabilities(): Set<string> {
  // org_admin's own capabilities and every ancestor's.
  const roles = load(readFileSync(STANDARD_ROLES, "utf-8")) as Record<
    string,
    { parents: string[]; capabilities: string[] }
  >;
  const held = new Set<string>();
  const walk = (id: string) => {
    roles[id].capabilities.forEach((c) => held.add(c));
    roles[id].parents.forEach(walk);
  };
  walk("org_admin");
  return held;
}

/** Every path the tour navigates to, without its query string. */
function tourRoutes(): string[] {
  const source = readFileSync(resolve(SRC, "tour/tourSteps.ts"), "utf-8");
  const routes = new Set<string>();
  for (const m of source.matchAll(/route:\s*[`"]([^`"$]*)/g)) {
    const path = m[1].split("?")[0];
    if (path.startsWith("/")) routes.add(path);
  }
  return [...routes];
}

/** The gate of a route every member opens (`capability={EVERY_MEMBER}`). */
const EVERY_MEMBER_GATE = "EVERY_MEMBER";

/** path → the capability its <Route> gate names, for the JSX route table in App.tsx. */
function routeCapabilities(): Record<string, string> {
  const source = readFileSync(resolve(SRC, "App.tsx"), "utf-8");
  const out: Record<string, string> = {};
  // A route is `path="/x"` followed, before the next `path=`, by the gate that wraps its element.
  const blocks = source.split(/path=/).slice(1);
  for (const block of blocks) {
    const path = /^"([^"]+)"/.exec(block);
    if (!path) continue;
    const cap = /capability=\{?(?:"([a-z_]+)"|(EVERY_MEMBER)\})/.exec(block);
    if (cap) out[path[1]] = cap[1] ?? cap[2];
  }
  // Paths sharing one gate are a list mapped onto a single <Route path={path}> (the Python and
  // Notebook tabs).
  for (const m of source.matchAll(
    /\{\[((?:\s*"\/[^"]+",?)+)\s*\]\.map\(\(path\)[\s\S]*?capability=\{?"([a-z_]+)"/g,
  )) {
    for (const path of m[1].matchAll(/"([^"]+)"/g)) out[path[1]] = m[2];
  }
  // The Admin surfaces are a `[path, capability]` table rather than JSX routes; a row every member
  // opens names EVERY_MEMBER.
  for (const m of source.matchAll(/\["(\/admin\/[^"]+)",\s*(?:"([a-z_]+)"|(EVERY_MEMBER))\]/g)) {
    out[m[1]] = m[2] ?? m[3];
  }
  return out;
}

describe("guided tour route gates", () => {
  const caps = orgAdminCapabilities();
  const declared = routeCapabilities();
  /** The gate of the route that serves `path`, a route with a parameter (/agents/:name) among them. */
  const gateOf = (path: string): string | undefined =>
    declared[path] ??
    Object.entries(declared).find(
      ([route]) =>
        route.includes(":") && new RegExp(`^${route.replace(/:\w+/g, "[^/]+")}$`).test(path),
    )?.[1];

  it("reads the org_admin seed", () => {
    expect(caps.has("table_registration")).toBe(true);
    // The platform wildcard is what org_admin deliberately does NOT hold (REQ-1297).
    expect(caps.has("admin")).toBe(false);
  });

  it.each(tourRoutes())("an org_admin may reach %s", (route) => {
    const capability = gateOf(route);
    // A route with no gate, or one every member opens, is reachable by anyone signed in.
    if (capability === undefined || capability === EVERY_MEMBER_GATE) return;
    expect(caps.has(capability)).toBe(true);
  });

  // What the runner drops a step on is the step's own `capability`, so that declaration — not the
  // route table above — is what decides whether a viewer is shown a page. If it disagrees with the
  // gate, the tour either walks into NotAuthorized and hangs, or hides a page the viewer could see.
  // REQ-1590: a step may name a STRICTER right than its route's gate when what it points at is not
  // on the page for everyone the route admits. /context/ontology opens to a reader, but the glossary
  // step highlights the AI-generation buttons, which only a curator is shown. The right named must
  // still carry the viewer through the gate, which is what this map records — and the seeds grant
  // glossary_rw only alongside glossary_read.
  const IMPLIED_GATE: Record<string, string> = {
    glossary_rw: "glossary_read",
    data_product_rw: "data_product_read",
  };

  it.each(TOUR_STEPS.filter((s) => s.route).map((s) => [s.key, s.route!, s.capability] as const))(
    "step %s declares the gate its route carries",
    (_key, route, capability) => {
      // REQ-1327: a route every member opens admits any step; the right a step names there is
      // stricter than the gate, and must be one the seeds grant.
      const gate = gateOf(route.split("?")[0]);
      if (gate === EVERY_MEMBER_GATE) {
        expect(caps.has(capability!)).toBe(true);
        return;
      }
      const opens = IMPLIED_GATE[capability!] ?? capability;
      expect(opens).toBe(gate);
    },
  );

  it.each(Object.entries(IMPLIED_GATE))("%s is seeded alongside %s", (strict, gate) => {
    expect(caps.has(strict)).toBe(true);
    expect(caps.has(gate)).toBe(true);
  });
});

describe("tour itinerary", () => {
  const all = (): number[] => tourItinerary(() => true);

  it("is every step when the viewer holds everything", () => {
    expect(all()).toEqual(TOUR_STEPS.map((_, i) => i));
  });

  it("is empty when the viewer holds nothing", () => {
    // Every step in the tour today sits under some gate, so a viewer with no rights has no tour —
    // which is what withholds the launcher and the welcome modal rather than offering an empty one.
    expect(tourItinerary(() => false)).toEqual([]);
  });

  it("drops a routeless step along with the route it continues on", () => {
    // The Views chapter: /views is the route owner, and the steps after it that omit `route` are
    // continuations of that page — several via a clickBefore the owner's step opened. Withholding
    // create_view must take the whole chapter, not just the step that names the route.
    const kept = tourItinerary((c) => c !== "create_view");
    for (const i of kept) {
      const route = stepRoute(i);
      if (route === undefined) continue;
      const owner = TOUR_STEPS.slice(0, i + 1).findLast((s) => s.route);
      expect(owner?.capability).not.toBe("create_view");
    }
    // And it really did remove some — a filter that dropped nothing would pass the loop above.
    expect(kept.length).toBeLessThan(TOUR_STEPS.length);
  });

  it("keeps the steps of the chapters that survive", () => {
    const kept = tourItinerary((c) => c !== "create_view");
    const keys = kept.map((i) => TOUR_STEPS[i].key);
    expect(keys).toContain("step0"); // /sources — source_registration, untouched
    expect(keys).not.toContain("step20"); // /views
    expect(keys).toContain("step22"); // /lineage — view_governance, untouched
    const ungoverned = tourItinerary((c) => c !== "view_governance").map((i) => TOUR_STEPS[i].key);
    expect(ungoverned).not.toContain("step22");
  });

  it("refuses a routed step that names no capability", () => {
    // The runner cannot decide whether to show a page whose gate is undeclared, and guessing is
    // how the lineage step came to hang. Surfacing it as an error is the point.
    const routed = TOUR_STEPS.find((s) => s.route)!;
    const saved = routed.capability;
    routed.capability = undefined;
    try {
      expect(() => tourItinerary(() => true)).toThrow(/no capability/);
    } finally {
      routed.capability = saved;
    }
  });
});
