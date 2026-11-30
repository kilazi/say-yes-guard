#!/bin/sh
# say-yes-guard hook entry: runs one stdlib-only Python check, lets go if python3 is missing.
#   run.sh whip    Stop: block a permission ask after a direct request
#   run.sh record  UserPromptSubmit: record the user's message in the go ledger
#   run.sh stop    Stop: block a re-ask of something the ledger already holds a go for
DIR=$(cd "$(dirname "$0")" && pwd)
if ! command -v python3 >/dev/null 2>&1; then
  cat >/dev/null
  exit 0
fi
case "$1" in
  whip) exec python3 "$DIR/whip_guard.py" ;;
  record) exec python3 "$DIR/go_ledger.py" ;;
  stop) exec python3 "$DIR/go_ledger.py" --stop ;;
  *) cat >/dev/null; exit 0 ;;
esac
