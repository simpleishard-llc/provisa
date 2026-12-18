// Copyright (c) 2026 Kenneth Stott
// Canary: 0f3a7c25-d1e8-4b96-82a4-5c9e61b7d3f0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Cloudflare Turnstile check for the site's forms. Not a route: it exports no onRequest*.
// Maintainer 2026-12-15: a bot submitted about 100 strangers' addresses to the release signup form,
// so the site mailed each a confirmation. Every form page renders a Turnstile widget and posts its
// token as `turnstile`; the handler verifies it with siteverify before it saves or sends anything.
// TURNSTILE_SECRET_KEY is a Pages secret (see wrangler.jsonc).

export const SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify";

// Turnstile tokens are at most 2048 characters.
const MAX_TOKEN = 2048;

// Returns a 4xx/5xx Response when the request's token does not pass, else null.
export async function checkTurnstile(env, request, token) {
  // Unset is a refusal, never a pass: a form with no check is the hole this closes.
  if (!env.TURNSTILE_SECRET_KEY) {
    return refuse("The form is not configured. Email us instead.", 500);
  }
  if (typeof token !== "string" || !token || token.length > MAX_TOKEN) {
    return refuse("Please complete the verification check, then send again.", 400);
  }
  const form = new FormData();
  form.append("secret", env.TURNSTILE_SECRET_KEY);
  form.append("response", token);
  const ip = request.headers.get("CF-Connecting-IP");
  if (ip) form.append("remoteip", ip);

  let outcome;
  try {
    const res = await fetch(SITEVERIFY_URL, { method: "POST", body: form });
    if (!res.ok) throw new Error(`siteverify ${res.status}`);
    outcome = await res.json();
  } catch {
    return refuse("We could not check the form right now. Try again.", 502);
  }
  if (outcome.success !== true) {
    return refuse("The verification check failed. Reload the page and try again.", 400);
  }
  return null;
}

function refuse(error, status) {
  return new Response(JSON.stringify({ error }), {
    status,
    headers: { "content-type": "application/json" },
  });
}
