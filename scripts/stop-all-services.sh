#!/usr/bin/env bash
# End the servers this checkout's start-ui-install.sh or start-ui.sh started: the uvicorn backend
# (reloader + multiprocessing worker, and a regional demo's headless nodes) and the Vite UI dev
# server. Theirs are the ones each start recorded, and this checkout's processes on their ports; a
# port held by anything else is named and its holder left running (scripts/own-processes.sh).
# The admin-triggered shutdown (provisa/api/admin/lifecycle_router.py) runs this.
#
# macOS, Linux, and WSL only (Windows runs this launcher under WSL, never natively -- see is_wsl()
# in start-ui-install.sh).
set -uo pipefail

PROVISA_API_PORT="${PROVISA_API_PORT:-8001}"
PROVISA_UI_PORT="${PROVISA_UI_PORT:-3000}"
OWN_CHECKOUT="$(cd "$(dirname "$0")/.." && pwd)"
. "$OWN_CHECKOUT/scripts/own-processes.sh"

echo "Stopping this checkout's Provisa services (ports $PROVISA_UI_PORT/$PROVISA_API_PORT)"
own_end_recorded
_rc=0
own_free_port "$PROVISA_API_PORT" "the backend's, PROVISA_API_PORT" || _rc=1
own_free_port "$PROVISA_UI_PORT" "the UI's, PROVISA_UI_PORT" || _rc=1
exit "$_rc"
