// Copyright (c) 2026 Kenneth Stott
// Canary: 17809462-fd76-4996-a463-b33af85986de
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19): Polly's working mark, three dots pulsing in turn, shown in her live
// row while she answers and has written nothing yet. Still under reduced motion (the CSS).

import "./ChatWorkingMark.css";

export function ChatWorkingMark() {
  return (
    <span
      data-testid="chat-working-mark"
      className="chat-working-mark"
      role="status"
      aria-label="Polly is working"
    >
      <span className="chat-working-mark-dot" />
      <span className="chat-working-mark-dot" />
      <span className="chat-working-mark-dot" />
    </span>
  );
}
