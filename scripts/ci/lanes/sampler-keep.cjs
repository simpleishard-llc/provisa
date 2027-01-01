// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Uploads the sampler's readings while the lane runs, so they outlive a runner that is lost
// ("The hosted runner lost communication with the server"). Such a job has no artifact, since its
// upload steps never run, and no log either: GitHub keeps a job's log only once the runner has
// uploaded it (run 52308773230, job 161777827254: BlobNotFound after 84 minutes of output). So
// printing the readings would lose them too.
//
//   node sampler-keep.cjs <directory> <artifact name>     uploads until killed (the job's end)
//
// Every minute the directory goes up as <artifact name>-0 or <artifact name>-1, in turn: an upload
// deletes the artifact it replaces first, so the other one is always whole. The uploader is
// actions/upload-artifact itself, which the runner has already downloaded for the job's own upload
// steps. It needs the job's artifact token, which GitHub gives to actions and not to `run` steps:
// lane.yml starts this from actions/github-script.

const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const INTERVAL_MS = 60_000;

const [directory, name] = process.argv.slice(2);
if (!directory || !name) throw new Error("usage: sampler-keep.cjs <directory> <artifact name>");

const { RUNNER_WORKSPACE, ACTIONS_RUNTIME_TOKEN, ACTIONS_RESULTS_URL } = process.env;
if (!ACTIONS_RUNTIME_TOKEN || !ACTIONS_RESULTS_URL) {
  throw new Error("no artifact token in the environment: start this from an action, not a run step");
}
const uploader = path.join(
  RUNNER_WORKSPACE,
  "../_actions/actions/upload-artifact/v4/dist/upload/index.js",
);
if (!fs.existsSync(uploader)) throw new Error(`no actions/upload-artifact@v4 at ${uploader}`);

const env = {
  ...process.env,
  INPUT_PATH: directory,
  INPUT_OVERWRITE: "true",
  "INPUT_IF-NO-FILES-FOUND": "error",
  "INPUT_INCLUDE-HIDDEN-FILES": "false",
  "INPUT_RETENTION-DAYS": "7",
};
// The files of the step that started this, gone when it ended; the uploader writes to them if named.
delete env.GITHUB_OUTPUT;
delete env.GITHUB_STATE;

function upload(turn) {
  const done = spawnSync(process.execPath, [uploader], {
    env: { ...env, INPUT_NAME: `${name}-${turn}` },
    encoding: "utf8",
    timeout: INTERVAL_MS,
  });
  const outcome = done.status === 0 ? "uploaded" : `NOT uploaded (${done.error ?? done.status})`;
  console.log(`${new Date().toISOString()} ${name}-${turn}: ${outcome}`);
  if (done.status !== 0) console.log(`${done.stdout}${done.stderr}`);
}

let turn = 0;
setInterval(() => {
  upload(turn);
  turn = 1 - turn;
}, INTERVAL_MS);
