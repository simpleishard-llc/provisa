// Copyright (c) 2026 Kenneth Stott
// Canary: c0ea9990-6710-44f9-92d8-f2c248ac1dec
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// ErdView (a canvas jsdom cannot draw) as a page's test stands it in: the address it reads its view
// and focus from, the item it is told is open, and a click on it opening "company".

import { useLocation } from "react-router-dom";

export function ErdView({
  page,
  selected,
  onOpen,
}: {
  page: string;
  selected?: string | null;
  onOpen?: (id: string) => void;
}) {
  const { search } = useLocation();
  return (
    <button data-testid="erd-view-stub" onClick={() => onOpen?.("company")}>
      {`${page} ${selected ?? "none"} ${search}`}
    </button>
  );
}
