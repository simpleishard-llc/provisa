// Copyright (c) 2026 Kenneth Stott
// Canary: f4ddc7c7-92dd-44cf-be15-cf3851d2687e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Limits on the mail the site's forms send. Not a route: it exports no onRequest*.
// Maintainer 2026-12-15: a bot submitted about 100 strangers' addresses to the release signup form,
// so the site mailed each a confirmation. A visitor's address (CF-Connecting-IP) may send at most
// PER_IP_PER_HOUR form mails an hour, and an email address may be mailed a confirmation at most
// PER_ADDRESS_PER_DAY times in 24 hours. Each send is kept in D1's form_sends (site/schema.sql).

export const PER_IP_PER_HOUR = 5;
export const PER_ADDRESS_PER_DAY = 1;

// Returns a 4xx Response when this request may not send, else null and records the send.
// `address` is the email the confirmation goes to, or null when the mail goes to our own inbox.
export async function claimSend(env, request, address) {
  const ip = request.headers.get("CF-Connecting-IP");
  // Cloudflare sets this header on every request it forwards to a Pages Function.
  if (!ip) return refuse("Invalid request.", 400);
  if ((await sendsSince(env, "ip", ip, "-1 hours")) >= PER_IP_PER_HOUR) {
    return refuse("Too many requests from your address. Try again in an hour.", 429);
  }
  if (address && (await sendsSince(env, "address", address, "-1 days")) >= PER_ADDRESS_PER_DAY) {
    return refuse("We already sent a confirmation to this email in the last 24 hours. Check your inbox.", 429);
  }
  await record(env, "ip", ip);
  if (address) await record(env, "address", address);
  return null;
}

async function sendsSince(env, kind, key, window) {
  const row = await env.DB.prepare(
    "SELECT count(*) AS n FROM form_sends WHERE kind = ? AND key = ? AND at > datetime('now', ?)"
  )
    .bind(kind, key, window)
    .first();
  return row.n;
}

async function record(env, kind, key) {
  await env.DB.prepare("INSERT INTO form_sends (kind, key) VALUES (?, ?)").bind(kind, key).run();
}

function refuse(error, status) {
  return new Response(JSON.stringify({ error }), {
    status,
    headers: { "content-type": "application/json" },
  });
}
