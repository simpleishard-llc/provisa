// Copyright (c) 2026 Kenneth Stott
// Canary: 33e889d8-b588-4c3f-9c48-2d125621fd84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2180 (THE ASK ROW IS THE OWNER'S LIST): the questions a data product's owner writes on it,
// each with an optional saved query -- the client of provisa/api/admin/data_product_offers_router.py.

import { serverMessage, requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface ProductQuestion {
  question: string;
  /** The SQL that answers it, run as its reader's role; null for a question with none. */
  query: string | null;
}

async function call(op: string, productId: string, init?: RequestInit): Promise<ProductQuestion[]> {
  const resp = await fetch(
    `${API_BASE}/admin/data-products/${encodeURIComponent(productId)}/questions`,
    init,
  );
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, resp.status)));
  }
  return ((await resp.json()) as { questions: ProductQuestion[] }).questions;
}

export const fetchQuestions = (productId: string) => call("fetchQuestions", productId);

/** Replaces the product's whole list, in the order given. */
export const saveQuestions = (productId: string, questions: ProductQuestion[]) =>
  call("saveQuestions", productId, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ questions }),
  });
