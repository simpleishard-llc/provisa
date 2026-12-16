// Copyright (c) 2026 Kenneth Stott
// Canary: b072ab19-6c0f-44e7-9c1f-0df15f068e13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Cloudflare Pages Functions under site/functions are plain ESM with no types; the
// site/functions tests import them. The declarations live here, not beside the .js files, because
// Pages routes every .js and .ts file under site/functions.
// A handler takes the Pages context: the request and the bindings (D1 database, secrets, vars).

declare module "*/site/functions/api/register.js" {
  export function onRequestPost(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
}

declare module "*/site/functions/api/register/confirm.js" {
  export function onRequestGet(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
  export function onRequestPost(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
}

declare module "*/site/functions/api/subscribe.js" {
  export function onRequestPost(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
}

declare module "*/site/functions/api/subscribe/confirm.js" {
  export function onRequestGet(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
  export function onRequestPost(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
}

declare module "*/site/functions/api/contact.js" {
  export function onRequestPost(context: {
    request: Request;
    env: Record<string, unknown>;
  }): Promise<Response>;
}

declare module "*/site/functions/_lib/license.js" {
  // The signed bytes of a license: its fields except `sig`, keys sorted, as Python's json.dumps.
  export function canonicalPayload(
    obj: Record<string, string | number | boolean | null | undefined>,
  ): Uint8Array;
}

declare module "*/site/functions/_lib/send_limit.js" {
  export const PER_IP_PER_HOUR: number;
  export const PER_ADDRESS_PER_DAY: number;
}
