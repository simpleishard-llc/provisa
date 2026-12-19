// The bindings `env` from cloudflare:test carries: wrangler.jsonc's plus the test secrets.
declare namespace Cloudflare {
  interface Env extends import('../src/env').Env {}
}
