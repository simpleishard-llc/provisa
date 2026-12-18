// Copyright (c) 2026 Kenneth Stott
// Canary: 4c8d1e7a-9b02-4f6e-a3d5-71e0b9c2f648
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// POST /api/contact — REQ-2286 (split from REQ-1052). The site's Contact sales form: one email
// carrying the visitor's name, email, company and message goes to the sales inbox, sent through
// the same Resend account as the site's other mail (REQ-1330's transactional provider). Reply-To
// is the visitor, so sales answers them by replying. Nothing is stored.
import { isValidEmail, sendEmail } from "../_lib/license.js";
import { claimSend } from "../_lib/send_limit.js";
import { checkTurnstile } from "../_lib/turnstile.js";

const CONTACT_SENDER = "Provisa website <website@provisa.dev>";
const MAX_LINE = 200;
const MAX_MESSAGE = 5000;

// A name or company is one line: folding whitespace keeps the subject a single header line.
function oneLine(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim();
}

export async function onRequestPost(context) {
  const { request, env } = context;

  let body;
  try {
    body = await request.json();
  } catch {
    return json({ error: "Invalid request." }, 400);
  }

  // Honeypot, matching /api/register's convention: bots fill it and are silently dropped.
  if (String(body.website ?? "").trim()) return json({ ok: true });

  const name = oneLine(body.name);
  const email = String(body.email ?? "").trim().toLowerCase();
  const company = oneLine(body.company);
  const message = String(body.message ?? "").trim();

  if (!name || name.length > MAX_LINE) return json({ error: "Please enter your name." }, 400);
  if (!isValidEmail(email)) return json({ error: "Please enter a valid email." }, 400);
  if (company.length > MAX_LINE) {
    return json({ error: `Please keep the company under ${MAX_LINE} characters.` }, 400);
  }
  if (!message) return json({ error: "Please enter a message." }, 400);
  if (message.length > MAX_MESSAGE) {
    return json({ error: `Please keep the message under ${MAX_MESSAGE} characters.` }, 400);
  }

  // The inbox is a Pages secret (see wrangler.jsonc). Unset is a refusal, never a silent drop: a
  // visitor told "we got it" when nobody did is worse than an error.
  if (!env.SALES_INBOX) {
    return json({ error: "The contact form is not configured. Email us instead." }, 500);
  }

  const unverified = await checkTurnstile(env, request, body.turnstile);
  if (unverified) return unverified;

  const limited = await claimSend(env, request, null);
  if (limited) return limited;

  const lines = [`Name: ${name}`, `Email: ${email}`];
  if (company) lines.push(`Company: ${company}`);
  const text = `${lines.join("\n")}\n\n${message}\n`;
  const html =
    lines.map((l) => `<p>${escapeHtml(l)}</p>`).join("") +
    `<p style="white-space:pre-wrap">${escapeHtml(message)}</p>`;

  try {
    await sendEmail(env, {
      to: env.SALES_INBOX,
      from: CONTACT_SENDER,
      replyTo: email,
      subject: `Contact sales: ${name}${company ? ` (${company})` : ""}`,
      text,
      html,
    });
  } catch {
    return json({ error: "Your message could not be sent. Try again." }, 502);
  }

  return json({ ok: true });
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json" },
  });
}
