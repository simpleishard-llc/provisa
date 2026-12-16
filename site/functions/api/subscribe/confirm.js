// Copyright (c) 2026 Kenneth Stott
// Canary: 646133ac-ae1e-48f0-b591-8ff3e7fd8783
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// /api/subscribe/confirm — REQ-2362 step 2: the link from the email api/subscribe.js sent.
// Mail security scanners and link previewers (Outlook Safe Links, corporate gateways) open every
// link in a message without a person, so the GET only shows a page with one Confirm button and
// never changes anything. Only that button's POST adds the address to the Resend release list.
// Navigated to directly by a browser, so every response is an HTML page, not JSON.
import { confirmSignup } from "../../_lib/releases.js";

// Same window as the license confirmation link (REQ-1793): an older link means sign up again.
const EXPIRY_HOURS = 48;

export async function onRequestGet(context) {
  const { request, env } = context;
  const token = new URL(request.url).searchParams.get("token") ?? "";
  const found = await pendingSignup(env, token);
  if (found.response) return found.response;
  return html(confirmPage(token));
}

export async function onRequestPost(context) {
  const { request, env } = context;
  const token = await formToken(request);
  const found = await pendingSignup(env, token);
  if (found.response) return found.response;

  try {
    await confirmSignup(env, found.row);
  } catch {
    return html(
      page("Something went wrong adding you to the list. Please try again, or write to support@provisa.dev.", true),
      502
    );
  }

  return html(
    page("You're confirmed. You'll get an email when a new release ships, and every one has an unsubscribe link.", false)
  );
}

// The token the Confirm form posts; "" for any other body, which the format check then refuses.
async function formToken(request) {
  const type = request.headers.get("content-type") ?? "";
  if (!type.startsWith("application/x-www-form-urlencoded")) return "";
  return String((await request.formData()).get("token") ?? "");
}

// The unconfirmed, unexpired signup for a token, or the page that says why there is none.
async function pendingSignup(env, token) {
  if (!/^[0-9a-f]{64}$/.test(token)) {
    return { response: html(page("This confirmation link is malformed.", true), 400) };
  }

  const row = await env.DB.prepare("SELECT * FROM release_signups WHERE token = ?")
    .bind(token)
    .first();

  if (!row) {
    return {
      response: html(page("This confirmation link is invalid or was replaced by a newer one.", true), 404),
    };
  }
  if (row.confirmed_at) {
    return {
      response: html(page("You're already confirmed. You'll get an email when a new release ships.", false)),
    };
  }
  const ageHours = (Date.now() - Date.parse(row.created_at + "Z")) / 3_600_000;
  if (ageHours > EXPIRY_HOURS) {
    return { response: html(page("This confirmation link has expired. Please sign up again.", true), 410) };
  }
  return { row };
}

function page(message, isError) {
  const next = isError ? `<a href="/#releases">Sign up again</a>` : `<a href="/">Back home</a>`;
  return shell(`<p>${message}</p><p>${next}</p>`);
}

// The page the emailed link opens: one button that POSTs the token back here.
function confirmPage(token) {
  return shell(
    `<p>Press Confirm to get an email when a new release ships.</p>` +
      `<form method="post" action="/api/subscribe/confirm">` +
      `<input type="hidden" name="token" value="${token}">` +
      `<button type="submit" class="btn btn-primary">Confirm</button></form>`
  );
}

function shell(content) {
  return (
    `<!doctype html><html lang="en"><head><meta charset="utf-8">` +
    `<title>Release emails - Provisa</title>` +
    `<meta name="viewport" content="width=device-width, initial-scale=1">` +
    `<link rel="stylesheet" href="/styles.css"></head>` +
    `<body><main class="container" style="padding:4rem 1rem;max-width:640px;margin:0 auto;">` +
    `<h1>Provisa</h1>${content}</main></body></html>`
  );
}

function html(body, status = 200) {
  return new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8" } });
}
