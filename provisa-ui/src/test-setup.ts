// Copyright (c) 2026 Kenneth Stott
// Canary: e160ce9d-5c95-44f8-8f27-ea54fab49af0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// waitFor/findBy* default to a 1 s wall-clock budget, which a loaded shared host overruns (a Modal's
// exit transition alone missed it at load average ~50). Sized for that host; see vitest.config.ts.
configure({ asyncUtilTimeout: 10000 });
// jsdom implements no IndexedDB, and the persisted Apollo cache (src/apolloClient.ts) lives there.
// A real in-memory implementation rather than a stub, so a test exercising the store gets the
// store's actual semantics — asynchronous, structured-clone, transactional.
import "fake-indexeddb/auto";
import { afterEach, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { warmupSettled } from "./pageChunks";
import { bindStorageScope, bindViewer, removeStored, storedKeys } from "./lib/browserStorage";

// @testing-library/react auto-cleanup doesn't reliably fire between tests in
// vitest's vmThreads pool.  Register it explicitly so DOM state never leaks.
afterEach(cleanup);

// App warms every page chunk once a route's page has arrived (pageChunks.ts). Unmounting the app
// stops it; the chunk it was loading is awaited here, so no import outlives the test file's
// environment.
afterEach(async () => {
  cleanup();
  await warmupSettled();
});

// REQ-2008: in the app every page mounts inside the scope gate, which binds the control plane and
// org the page saves its state under (lib/browserStorage). A component test renders a page without
// it, so it runs in this scope; a test of the scoping binds its own and this one is put back.
export const TEST_STORAGE_SCOPE = { controlPlaneId: "test-cp", orgId: "test-org" } as const;
// A file run in the node environment has no window, so browser storage calls are skipped there.
if (typeof window !== "undefined") {
  bindStorageScope(TEST_STORAGE_SCOPE);
  afterEach(() => bindStorageScope(TEST_STORAGE_SCOPE));
}
// REQ-2260: the scope gate binds the viewer with the scope; a component test is shown to this one.
export const TEST_VIEWER = "test-viewer";
if (typeof window !== "undefined") {
  bindViewer(TEST_VIEWER);
  afterEach(() => bindViewer(TEST_VIEWER));
}
// A 3D graph remembers its view settings in the browser (graphSettings.ts), every graph whether it
// draws parameterized tables (useIncludeParameterized.ts), and a list its filters
// (FilterInput, useRememberedChoice) and the Glossary its main panel; a test that changes one leaves
// it saved, and the next test's page would open with it. Each test starts from defaults.
// A file run in the node environment (`@vitest-environment node`) has no browser storage to clear.
afterEach(() => {
  if (typeof window === "undefined") return;
  bindStorageScope(TEST_STORAGE_SCOPE);
  for (const key of storedKeys())
    if (/^(graph3d|graph|filter|glossary|detail)\./.test(key)) removeStored(key);
});

// Mantine components (ScrollArea, Select, transitions) depend on browser APIs
// jsdom does not implement. Provide the standard polyfills once, globally, so
// every component test can render Mantine without per-test boilerplate.
if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as MediaQueryList;
}
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = globalThis.ResizeObserver ?? (ResizeObserverStub as never);

// jsdom has no IntersectionObserver either: a 3D stage watches whether it is on screen to draw
// nothing while it is not (profile3d/frameLoop.ts). A test that needs an element seen stubs its own.
class IntersectionObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
}
globalThis.IntersectionObserver =
  globalThis.IntersectionObserver ?? (IntersectionObserverStub as never);
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = vi.fn();
}

// CodeMirror measures text with Range.getClientRects / getBoundingClientRect, which jsdom does
// not implement. Polyfill once globally so any test that renders a code-editor field (via
// ConnectorSetupFields, GrpcPage, etc.) does not throw. Matches the per-file stub already in
// src/__tests__/GrpcPageNavPayload.test.tsx; kept here so new tests need no per-file boilerplate.
if (typeof Range !== "undefined") {
  Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
  Range.prototype.getBoundingClientRect = () => new DOMRect();
}

// @react-aria/interactions patches HTMLElement.prototype.focus at module-init time.
// In jsdom vm contexts the property can be accessor-only; re-declare as a plain
// writable value so the assignment doesn't throw in strict-mode ES module scope.
if (typeof HTMLElement !== "undefined") {
  const desc = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "focus");
  if (desc) {
    const fn = "value" in desc ? desc.value : desc.get?.call(HTMLElement.prototype);
    Object.defineProperty(HTMLElement.prototype, "focus", {
      configurable: true,
      writable: true,
      value: typeof fn === "function" ? fn : () => {},
    });
  }
}

// REQ-2281: every column cell asks /admin/entities/columns which entity it feeds. jsdom cannot parse
// the relative URL, so a test rendering a column cell without its own stub would log an unhandled
// failure. Each test reads an empty map unless it mocks ../api/entities itself.
vi.mock("./api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./api/entities")>()),
  fetchEntityColumns: vi.fn().mockResolvedValue({}),
}));
