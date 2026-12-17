// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
//
// PostGraphile served as its documentation gives for a library (REQ-2396): postgraphile() over the
// bench's preset (graphile.config.mjs), its grafserv Node adaptor on a node:http server, on the
// preset's host and port. PM2's cluster mode runs it (pm2.config.cjs): the postgraphile CLI parses
// process.argv, which in a PM2 instance holds pm2-runtime's own arguments ("Unknown arguments:
// start, pm2.config.cjs"), so the CLI cannot be PM2's app. Anything that fails stops the process.
import { createServer } from "node:http";
import { postgraphile } from "postgraphile";
import { grafserv } from "postgraphile/grafserv/node";
import preset from "./graphile.config.mjs";

const fail = (error) => {
  console.error(error);
  process.exit(1);
};
const serv = postgraphile(preset).createServ(grafserv);
const server = createServer();
server.on("error", fail);
serv.addTo(server).catch(fail);
server.listen(preset.grafserv.port, preset.grafserv.host, () => {
  console.log(`PostGraphile listening on ${preset.grafserv.host}:${preset.grafserv.port}`);
});
