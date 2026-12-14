// Probe: React's scheduler keeps the setImmediate it finds when it loads; each draw starts 100 ms
// late, as on a loaded host. Everything else keeps the real one.
const real = globalThis.setImmediate;
const later = globalThis.setTimeout;
globalThis.setImmediate = ((f: () => void) => later(f, 100)) as never;
await import("react-dom/client");
globalThis.setImmediate = real;
export {};
