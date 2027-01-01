# shellcheck shell=bash
# Ending the processes THIS checkout started, and no others: sourced by start-ui-install.sh,
# start-ui.sh, scripts/stop-all-services.sh and demo/named/perf/bench/orchestrate.sh, with
# OWN_CHECKOUT set to the checkout's directory.
#
# Several checkouts (worktrees, test servers) run the same `uvicorn main:app` and vite commands on
# one machine, so a command line says nothing about whose process it is. Two things do:
#   - the record: a start writes each server's pid and start time to .logs/own/<name>.pid;
#   - the working directory: every start runs its backend in the checkout and vite in its
#     provisa-ui/, and a process keeps that directory when its parent dies. The match is exact: a
#     worktree may lie inside the checkout, or share its name's beginning.
# A recorded pid is ended only when its start time and its directory still match; a process found on
# a port only when its directory does. Anything else is named and left running.
#
# Runs on macOS (bash 3.2) and Linux, under set -euo pipefail.

OWN_CHECKOUT="$(cd "${OWN_CHECKOUT:?the directory of the checkout whose processes these are}" && env pwd -P)"
OWN_RECORDS="$OWN_CHECKOUT/.logs/own"

# A shell running start-ui-install.sh ("bash ./start-ui-install.sh --demo", as the shebang starts
# it), not any command line that only mentions it: a `bash -c` launcher that starts the script
# (devcontainer-smoke's runCmd) has the name in its arguments.
_own_launcher_re='^[^ ]*sh( -[^ c]+)* [^ ]*start-ui-install\.sh( |$)'

# A process's working directory; nothing when it is gone or another user's.
_own_cwd() {
  if [ -d /proc/self ]; then
    readlink "/proc/$1/cwd" 2>/dev/null || true
  else
    # -b -w: no kernel call that a stalled network mount could block.
    lsof -S 2 -bnw -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' || true
  fi
}

# True when the process runs in this checkout.
own_is_ours() {
  case "$(_own_cwd "$1")" in
    "$OWN_CHECKOUT" | "$OWN_CHECKOUT/provisa-ui") return 0 ;;
    *) return 1 ;;
  esac
}

# A process's start time, the same text at every call; nothing when it is gone. On Linux the
# kernel's own count (field 22 of /proc/PID/stat; the name before it may hold spaces), since ps
# derives a date from it that can differ by a second between calls. On macOS ps's date, whatever the
# caller's locale and time zone.
_own_started() {
  if [ -d /proc/self ]; then
    sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f20 || true
  else
    LC_ALL=C TZ=UTC0 ps -o lstart= -p "$1" 2>/dev/null || true
  fi
}

# SIGKILL a process and everything under it, except this script: the backend launches
# stop-all-services.sh, which must outlive it. SIGKILL also ends a process suspended with Ctrl-Z.
own_end_tree() {
  local pids
  pids="$(ps -Ao pid=,ppid= | awk -v root="$1" -v self="$$" '
    { kids[$2] = kids[$2] " " $1 }
    function walk(pid, list, n, i) {
      if (pid == self) return
      print pid
      n = split(kids[pid], list, " ")
      for (i = 1; i <= n; i++) walk(list[i])
    }
    END { walk(root) }')"
  # A process of the list may have ended since; the port check below sees any that has not.
  # shellcheck disable=SC2086  # one argument per pid
  kill -9 $pids 2>/dev/null || true
}

# own_record <name> <pid>: this start's server <name>. One that has already ended is recorded with no
# start time, which names no process; the caller's own wait reports it.
own_record() {
  mkdir -p "$OWN_RECORDS"
  printf '%s\n%s\n' "$2" "$(_own_started "$2")" >"$OWN_RECORDS/$1.pid"
}

# own_end_recorded [name]: end the server a start of this checkout recorded under the name, or every
# recorded one, and forget the record. A record whose pid is gone, or now belongs to another
# process, ends nothing.
own_end_recorded() {
  local file pid started
  for file in "$OWN_RECORDS"/${1:-*}.pid; do
    [ -f "$file" ] || continue
    pid="$(sed -n 1p "$file")"
    started="$(sed -n 2p "$file")"
    if [ -n "$pid" ] && [ -n "$started" ] && [ "$(_own_started "$pid")" = "$started" ] \
        && own_is_ours "$pid"; then
      own_end_tree "$pid"
    fi
    rm -f "${file:?}"
  done
}

# True when something accepts a connection on 127.0.0.1:$1. curl, not lsof (which can block on a
# process whose files lie on a stalled network mount) and not nc (whose connect timeout has a
# different flag on every system). 7 is curl's "could not connect"; a suspended server times out.
port_in_use() {
  local rc=0
  curl -s -o /dev/null --noproxy '*' --connect-timeout 1 --max-time 1 "http://127.0.0.1:$1/" || rc=$?
  [ "$rc" -ne 7 ]
}

# The pids listening on a port (a client connected to it, such as a browser, is not one). macOS
# ships no `timeout`, and an lsof stuck on a hung mount ignores SIGKILL, so it is polled for up to
# ~3s and never waited on.
_own_listeners() {
  local tmp lp _w
  tmp="$(mktemp)"
  lsof -S 2 -bnPw -iTCP:"$1" -sTCP:LISTEN -t >"$tmp" 2>/dev/null &
  lp=$!
  for _w in $(seq 1 30); do
    kill -0 "$lp" 2>/dev/null || break
    sleep 0.1
  done
  kill -9 "$lp" 2>/dev/null || true
  cat "$tmp"
  rm -f "${tmp:?}"
}

# own_free_port <port> <what needs it>: end this checkout's processes listening on the port and wait
# until it is free. A port held by anything else is reported, its holder left running, and the
# return is 1.
own_free_port() {
  local port="$1" what="$2" pid state others _i
  for _i in $(seq 1 10); do
    port_in_use "$port" || return 0
    others=""
    for pid in $(_own_listeners "$port"); do
      if own_is_ours "$pid"; then
        own_end_tree "$pid"
        continue
      fi
      # One that ended since it was listed holds nothing.
      state="$(ps -o stat= -p "$pid" 2>/dev/null || true)"
      case "$state" in "" | Z*) continue ;; esac
      others="$others
  PID $pid: $(ps -o command= -p "$pid" 2>/dev/null | cut -c1-200)"
    done
    if [ -n "$others" ]; then
      echo "Port $port ($what) is held by a process this checkout ($OWN_CHECKOUT) did not start; it is left running:$others" >&2
      return 1
    fi
    sleep 1
  done
  echo "Port $port ($what) is still in use, and its holder is not one this user can see." >&2
  return 1
}

# The pids of this checkout's running start-ui-install.sh, without the calling script and the
# subshell a caller's $(own_launchers) runs in, whose command line is the script's own.
own_launchers() {
  local pid self
  self="$(exec sh -c 'echo $PPID')"
  for pid in $(pgrep -f "$_own_launcher_re"); do
    [ "$pid" = "$$" ] && continue
    [ "$pid" = "$self" ] && continue
    if own_is_ours "$pid"; then echo "$pid"; fi
  done
}
