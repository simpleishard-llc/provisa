// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// PostGraphile with OpenTelemetry on (REQ-2403, the bench's observed configuration): loaded before
// the server (`node --import`, start.sh) when BENCH_OTEL is on, never otherwise. PostGraphile has no
// OpenTelemetry export of its own, so this is the OpenTelemetry Node SDK with the instrumentations
// of what serves a request: HTTP and the pg driver. Every request is traced (the SDK's default
// sampler) and sent to the OTLP receiver the standard variables name (OTEL_EXPORTER_OTLP_ENDPOINT,
// OTEL_TRACES_EXPORTER, ...).
import { HttpInstrumentation } from "@opentelemetry/instrumentation-http";
import { PgInstrumentation } from "@opentelemetry/instrumentation-pg";
import { NodeSDK } from "@opentelemetry/sdk-node";

// PostGraphile's packages are CommonJS: the instrumentations patch what they require. The loader hook
// for ES modules is not registered: Node refuses to load the preset's packages through it.

new NodeSDK({ instrumentations: [new HttpInstrumentation(), new PgInstrumentation()] }).start();
