// Copyright (c) 2026 Kenneth Stott
// Canary: 495e4915-d259-4180-8437-33b1d75f83f9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** REQ-1571: the routes that establish who someone is, shown without the app around them. */
export function isIdentityPath(pathname: string): boolean {
  return pathname === "/login" || pathname === "/register";
}
