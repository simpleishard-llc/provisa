// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// Apollo Server + Prisma with OpenTelemetry on (REQ-2403, the bench's observed configuration):
// loaded before the server (`node --import`, start.sh) when BENCH_OTEL is on, never otherwise. The
// OpenTelemetry Node SDK with the instrumentations of what serves a request: HTTP, graphql-js and
// Prisma's own. Every request is traced (the SDK's default sampler) and sent to the OTLP receiver
// the standard variables name (OTEL_EXPORTER_OTLP_ENDPOINT, OTEL_TRACES_EXPORTER, ...).
import { register } from "node:module";
import { GraphQLInstrumentation } from "@opentelemetry/instrumentation-graphql";
import { HttpInstrumentation } from "@opentelemetry/instrumentation-http";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { PrismaInstrumentation } from "@prisma/instrumentation";

// The server is ES modules: OpenTelemetry patches those through its loader hook.
register("@opentelemetry/instrumentation/hook.mjs", import.meta.url);

new NodeSDK({
  instrumentations: [new HttpInstrumentation(), new GraphQLInstrumentation(), new PrismaInstrumentation()],
}).start();
