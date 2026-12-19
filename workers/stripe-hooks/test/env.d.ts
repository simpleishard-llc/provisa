// Copyright (c) 2026 SimpleIsHard LLC
// Canary: bd8ae79c-a02e-4e6f-a52e-d1a17a1601c0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The bindings `env` from cloudflare:test carries: wrangler.jsonc's plus the test secrets.
declare namespace Cloudflare {
  interface Env extends import('../src/env').Env {}
}
