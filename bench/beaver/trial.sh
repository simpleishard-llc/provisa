#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# One step of the BEAVER trial (PROTOCOL.md) on a CI runner, as beaver-trial.yml runs it:
#   trial.sh setup | databases | data | questions | retrieve | build <derived|assisted> | arm <raw|derived|assisted>
#
# The repository's logs are public and the dataset is behind a sign-in. So each step's output goes to
# a file on the runner, never uploaded, and the log gets counts, scores and, when a step fails, its
# exit code, the class of the error and the line of this repository that raised it (failure.py).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${RUNNER_TEMP:?}/beaver-trial"
BEAVER="$WORK/beaver"
COMMIT=81a2a88
PY="$HERE/../../.venv/bin/python"
mkdir -p "$WORK/logs" "$WORK/records"

quietly() { # quietly <name> <command...>
  local name="$1" log="$WORK/logs/$1.log"
  shift
  local began=$SECONDS
  local code=0
  "$@" >"$log" 2>&1 || code=$?
  if [ "$code" = 0 ]; then
    echo "$name: done in $((SECONDS - began))s"
    return
  fi
  local reason
  reason="$("$PY" "$HERE/failure.py" "$log")"
  echo "::error::$name failed with exit code $code after $((SECONDS - began))s ($reason)"
  exit 1
}

case "${1:?a step}" in
  setup)
    git clone -q https://github.com/beaverbench/beaver.git "$BEAVER"
    git -C "$BEAVER" checkout -q "$COMMIT"
    git -C "$BEAVER" apply "$HERE/claudecode-provisa.patch"
    # Tools of the trial alone, in no lock file: nothing of them ships.
    quietly packages uv pip install --python "$PY" claude-agent-sdk==0.2.205 datasets==5.2.0 \
      mysql-connector-python==26.10.0 sqlparse==0.6.1
    ;;
  databases)
    # Not the job's services: when a job ends GitHub prints what its services logged, and PostgreSQL
    # logs each statement that fails, table names and all.
    # The product's own image: its control plane needs pgvector.
    quietly start-postgres docker run -d --name beaver-postgres --shm-size=264m \
      -e POSTGRES_PASSWORD="$PG_PASSWORD" -p "$PG_PORT:5432" pgvector/pgvector:pg16-trixie
    quietly start-mysql docker run -d --name beaver-mysql \
      -e MYSQL_ROOT_PASSWORD="$MYSQL_PASSWORD" -p "$MYSQL_PORT:3306" mysql:8.4
    # Asked over TCP: the first start's temporary servers listen on their sockets alone.
    ready() {
      local tries=0
      until docker exec beaver-postgres pg_isready -h 127.0.0.1 -U "$PG_USER" &&
        docker exec -e MYSQL_PWD="$MYSQL_PASSWORD" beaver-mysql \
          mysql -h 127.0.0.1 -u "$MYSQL_USER" -e 'SELECT 1'; do
        tries=$((tries + 1))
        [ "$tries" -lt 60 ] || return 1
        sleep 3
      done
    }
    quietly databases-ready ready
    ;;
  data)
    cd "$BEAVER"
    quietly questions-download "$PY" data/download_hf.py --sample 100
    quietly dump-download "$PY" -c "from huggingface_hub import hf_hub_download as get
get('beaverbench/beaver-table', 'beaver_db.zip', repo_type='dataset', local_dir='$WORK/dump')"
    quietly unzip unzip -q "$WORK/dump/beaver_db.zip" -d "$WORK/dump/sql"
    du -sm "$WORK/dump/sql" | awk '{print "dump unpacked: " $1 " MB"}'
    load() {
      find "$WORK/dump/sql" -name '*.sql' -not -path '*/__MACOSX/*' -print0 | sort -z |
        while IFS= read -r -d '' dump; do
          MYSQL_PWD="$MYSQL_PASSWORD" mysql -h "$MYSQL_HOST" -P "$MYSQL_PORT" -u "$MYSQL_USER" <"$dump" || exit 1
        done
    }
    quietly load load
    ;;
  questions)
    quietly pick "$PY" "$HERE/pick_questions.py" --beaver "$BEAVER" --dataset "$DATASET"
    [ "$QUESTIONS" != 0 ] || exit 0 # a build alone asks none; that the trial's can be picked is checked
    # A smoke run asks the first of the five questions kept apart from the trial's.
    quietly smoke-questions "$PY" -c "import json
folder, asked = '$BEAVER/data/$DATASET', int('$QUESTIONS')
smoke = json.load(open(folder + '/dev_smoke.json'))
assert 1 <= asked <= len(smoke), 'a smoke run asks 1 to %d questions' % len(smoke)
json.dump(smoke[:asked], open(folder + '/dev_sampled.json', 'w'))"
    ;;
  retrieve)
    cd "$BEAVER"
    quietly retrieve "$PY" retrieve/retrieve.py --dataset "$DATASET" --embed_provider openrouter
    ;;
  build)
    # The model alone: no question is asked and no AI is called.
    quietly "build-$2" "$PY" "$HERE/serve_model.py" --dataset "${DATASET/dw_real/dw}" --arm "$2" \
      --record "$WORK/records/$2.json" -- true
    cat "$WORK/records/$2.json"
    ;;
  arm)
    export PATH="$HERE/../../.venv/bin:$PATH"
    run=(bash "$BEAVER/eval/claudecode/run.sh" --model "$MODEL" --dataset "$DATASET" --setting 0
      --workers 3 --arm "$2" --timestamp trial)
    if [ "$2" = raw ]; then
      quietly "arm-$2" "${run[@]}"
    else
      # shellcheck disable=SC2016 # expanded by the inner shell: serve_model.py sets the address
      quietly "arm-$2" "$PY" "$HERE/serve_model.py" --dataset "${DATASET/dw_real/dw}" --arm "$2" \
        --record "$WORK/records/$2.json" -- \
        bash -c '"$@" --provisa_mcp "$PROVISA_MCP_URL"' _ "${run[@]}"
      cat "$WORK/records/$2.json"
    fi
    name="${MODEL//\//_}-beaver-$DATASET-setting0-$2-log-trial"
    cd "$BEAVER/eval"
    quietly "score-$2" "$PY" evaluate_ex_acc.py --dataset "$DATASET" \
      --input_dir "unified-output/claudecode/$name"
    quietly "report-$2" "$PY" "$HERE/report_arm.py" --arm "$2" \
      --output "claudecode/output/$name" --unified "unified-output/claudecode/$name" \
      --record "$WORK/records/$2-result.json"
    cat "$WORK/records/$2-result.json"
    ;;
  *)
    echo "no step $1" >&2
    exit 2
    ;;
esac
