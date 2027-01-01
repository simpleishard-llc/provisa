// Copyright (c) 2026 Kenneth Stott
// Canary: 533bbefa-405b-468b-bb46-9454735285c8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2467: a model change named by the first line of its commit message.

export const subject = (message: string) => message.split("\n", 1)[0];
