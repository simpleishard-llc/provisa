// Copyright (c) 2026 Kenneth Stott
// Canary: 180b45c9-17c7-4fb2-a4d7-d3f513ad7587
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368 (the aim is 5000 nodes): the Web Worker ELK lays a graph out in, off the page's thread,
// so a large graph never freezes the page. elkjs's worker script answers ELK's messages as is: Vite
// serves it as an asset and the worker loads it as a classic script.

import elkWorkerUrl from "elkjs/lib/elk-worker.min.js?url";

/** A new Web Worker running ELK, for elkLayout's ``workerFactory``. */
export const elkWorker = (): Worker => new Worker(elkWorkerUrl);
